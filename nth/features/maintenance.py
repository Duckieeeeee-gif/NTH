import time
from datetime import datetime, timedelta

import discord
from discord import app_commands
from discord.ext import tasks

from nth.client import bot, is_guild_admin, make_close_button, resolve_guild
from nth.config import VN
from nth.db import db

MAINT_SEGMENTS = 12


def maint_state(row, now_ts=None):
    """Trả về (trạng thái, phần trăm): upcoming / running / done / cancelled."""
    now_ts = now_ts if now_ts is not None else int(time.time())
    if row["cancelled"]:
        return "cancelled", 0
    if row["done"] or now_ts >= row["end_ts"]:
        return "done", 100
    if now_ts < row["start_ts"]:
        return "upcoming", 0
    total = max(1, row["end_ts"] - row["start_ts"])
    pct = int((now_ts - row["start_ts"]) / total * 100)
    return "running", max(0, min(99, pct))


def fmt_minutes(m: int) -> str:
    h, mm = divmod(int(m), 60)
    if h and mm:
        return f"{h} giờ {mm} phút"
    return f"{h} giờ" if h else f"{mm} phút"


def parse_start_time(text: str):
    """Bỏ trống = ngay bây giờ. Nhận 'HH:MM', 'dd/mm HH:MM' hoặc 'dd/mm/yyyy HH:MM' (giờ VN)."""
    text = (text or "").strip()
    cur = datetime.now(VN)
    if not text:
        return int(cur.timestamp())
    for fmt in ("%d/%m/%Y %H:%M", "%d/%m %H:%M"):
        try:
            d = datetime.strptime(text, fmt)
            if fmt == "%d/%m %H:%M":
                d = d.replace(year=cur.year)
            return int(d.replace(tzinfo=VN).timestamp())
        except ValueError:
            pass
    try:
        t = datetime.strptime(text, "%H:%M")
        d = cur.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
        if d < cur - timedelta(minutes=5):
            d += timedelta(days=1)
        return int(d.timestamp())
    except ValueError:
        return None


def get_maintenance(mid: int):
    return db.execute("SELECT * FROM maintenance WHERE id = ?", (mid,)).fetchone()


def get_active_maintenance():
    for row in db.execute("SELECT * FROM maintenance WHERE cancelled = 0 AND done = 0 ORDER BY id DESC"):
        if maint_state(row)[0] in ("upcoming", "running"):
            return row
    return None


def get_latest_maintenance():
    return db.execute("SELECT * FROM maintenance WHERE cancelled = 0 ORDER BY id DESC LIMIT 1").fetchone()


def apply_extend(mid: int, minutes: int, now_ts=None):
    now_ts = now_ts if now_ts is not None else int(time.time())
    row = get_maintenance(mid)
    base = row["end_ts"] if (not row["done"] and now_ts < row["end_ts"]) else now_ts
    db.execute(
        "UPDATE maintenance SET end_ts = ?, done = 0, extended = extended + 1, last_render = '' WHERE id = ?",
        (base + minutes * 60, mid),
    )
    db.commit()


def finish_maintenance_now(mid: int, now_ts=None):
    now_ts = now_ts if now_ts is not None else int(time.time())
    row = get_maintenance(mid)
    db.execute(
        "UPDATE maintenance SET done = 1, end_ts = ?, last_render = '' WHERE id = ?",
        (max(row["start_ts"], min(row["end_ts"], now_ts)), mid),
    )
    db.commit()


def cancel_maintenance(mid: int):
    db.execute("UPDATE maintenance SET cancelled = 1, last_render = '' WHERE id = ?", (mid,))
    db.commit()


def maint_bar(pct: int) -> str:
    filled = round(pct / 100 * MAINT_SEGMENTS)
    return f"`{'▰' * filled}{'░' * (MAINT_SEGMENTS - filled)}`"


def build_maintenance_layout(row) -> discord.ui.LayoutView:
    state, pct = maint_state(row)
    colors = {"upcoming": 0xF1C40F, "running": 0xE67E22, "done": 0x2ECC71, "cancelled": 0x95A5A6}
    start, end = row["start_ts"], row["end_ts"]

    box = discord.ui.Container(accent_colour=discord.Colour(colors[state]))
    head = "## THÔNG BÁO BẢO TRÌ"
    if row["tag_role_id"]:
        head = f"<@&{row['tag_role_id']}>\n" + head
    box.add_item(discord.ui.TextDisplay(head))

    body = f"### {row['title']}"
    if row["note"]:
        body += f"\n{row['note']}"
    box.add_item(discord.ui.TextDisplay(body))
    box.add_item(discord.ui.Separator())

    if state == "done":
        when = (
            f"**Bắt đầu:** <t:{start}:F>\n"
            f"**Hoàn tất lúc:** <t:{end}:F>\n"
            f"**Tổng thời gian:** {fmt_minutes(max(1, round((end - start) / 60)))}"
        )
    else:
        when = (
            f"**Bắt đầu:** <t:{start}:F>\n"
            f"**Dự kiến xong:** <t:{end}:F>\n"
            f"**Thời lượng dự kiến:** {fmt_minutes(max(1, round((end - start) / 60)))}"
        )
    box.add_item(discord.ui.TextDisplay(when))
    box.add_item(discord.ui.Separator())

    status = {
        "upcoming": f"**Sắp bảo trì** · bắt đầu <t:{start}:R>",
        "running": f"**Đang bảo trì** · dự kiến xong <t:{end}:R>",
        "done": "**Bảo trì hoàn tất.** Cảm ơn mọi người đã kiên nhẫn chờ đợi.",
        "cancelled": "**Đợt bảo trì này đã được hủy.**",
    }[state]
    box.add_item(
        discord.ui.TextDisplay(
            f"**Tiến độ bảo trì**\n{maint_bar(pct)} **{pct}%**\n{status}"
        )
    )

    foot = []
    if row["extended"]:
        foot.append(f"Đã gia hạn {row['extended']} lần")
    if state in ("upcoming", "running"):
        foot.append("Thanh tiến độ tự cập nhật mỗi phút")
    if foot:
        box.add_item(discord.ui.TextDisplay("-# " + " · ".join(foot)))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


async def refresh_maintenance_message(mid: int):
    row = get_maintenance(mid)
    if not row or not row["message_id"]:
        return
    try:
        channel = bot.get_channel(row["channel_id"]) or await bot.fetch_channel(row["channel_id"])
        await channel.get_partial_message(row["message_id"]).edit(view=build_maintenance_layout(row))
    except (discord.HTTPException, AttributeError):
        pass


@tasks.loop(seconds=60)
async def maintenance_ticker():
    now_ts = int(time.time())
    rows = db.execute(
        "SELECT * FROM maintenance WHERE cancelled = 0 AND done = 0 AND message_id IS NOT NULL"
    ).fetchall()
    for row in rows:
        state, pct = maint_state(row, now_ts)
        if state == "done":
            db.execute("UPDATE maintenance SET done = 1, last_render = 'done' WHERE id = ?", (row["id"],))
            db.commit()
            await refresh_maintenance_message(row["id"])
            continue
        key = f"{state}:{pct}:{row['end_ts']}"
        if key != row["last_render"]:
            db.execute("UPDATE maintenance SET last_render = ? WHERE id = ?", (key, row["id"]))
            db.commit()
            await refresh_maintenance_message(row["id"])


@maintenance_ticker.before_loop
async def _maintenance_ticker_wait():
    await bot.wait_until_ready()


class MaintenancePanel(discord.ui.LayoutView):
    """Bảng điều khiển bảo trì (chỉ admin thấy): gia hạn, hoàn tất sớm, hủy."""

    def __init__(self, mid: int):
        super().__init__(timeout=900)
        self.mid = mid
        self.build()

    def build(self):
        self.clear_items()
        row = get_maintenance(self.mid)
        box = discord.ui.Container(accent_colour=discord.Colour(0xE67E22))
        box.add_item(discord.ui.TextDisplay("## Điều Khiển Bảo Trì"))
        if not row or row["cancelled"]:
            box.add_item(discord.ui.TextDisplay("Không có đợt bảo trì nào để điều khiển."))
            close_row = discord.ui.ActionRow()
            close_row.add_item(make_close_button(self))
            box.add_item(close_row)
            self.add_item(box)
            return

        state, pct = maint_state(row)
        label = {
            "upcoming": "Sắp bảo trì",
            "running": f"Đang bảo trì ({pct}%)",
            "done": "Đã hoàn tất",
            "cancelled": "Đã hủy",
        }[state]
        box.add_item(
            discord.ui.TextDisplay(
                f"**{row['title']}**\n{label}\nDự kiến xong: <t:{row['end_ts']}:t> (<t:{row['end_ts']}:R>)"
            )
        )

        def mk(label_, style, cb, disabled=False):
            b = discord.ui.Button(label=label_, style=style, disabled=disabled)
            b.callback = cb
            return b

        row1 = discord.ui.ActionRow()
        row1.add_item(mk("+15 phút", discord.ButtonStyle.primary, self.make_extend(15)))
        row1.add_item(mk("+30 phút", discord.ButtonStyle.primary, self.make_extend(30)))
        row1.add_item(mk("Hoàn tất ngay", discord.ButtonStyle.success, self.on_finish, disabled=(state != "running")))
        row1.add_item(mk("Hủy bảo trì", discord.ButtonStyle.danger, self.on_cancel, disabled=(state == "done")))
        box.add_item(row1)

        close_row = discord.ui.ActionRow()
        close_row.add_item(make_close_button(self))
        box.add_item(close_row)
        box.add_item(
            discord.ui.TextDisplay("-# Thông báo công khai ở kênh chat sẽ tự cập nhật ngay sau khi bạn bấm.")
        )
        self.add_item(box)

    async def _check(self, interaction: discord.Interaction) -> bool:
        guild = resolve_guild(interaction)
        if guild and await is_guild_admin(guild, interaction.user.id):
            return True
        await interaction.response.send_message("Chỉ Quản trị viên mới điều khiển được bảo trì.", ephemeral=True)
        return False

    def make_extend(self, minutes: int):
        async def cb(interaction: discord.Interaction):
            if not await self._check(interaction):
                return
            apply_extend(self.mid, minutes)
            await refresh_maintenance_message(self.mid)
            self.build()
            await interaction.response.edit_message(view=self)
        return cb

    async def on_finish(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        finish_maintenance_now(self.mid)
        await refresh_maintenance_message(self.mid)
        self.build()
        await interaction.response.edit_message(view=self)

    async def on_cancel(self, interaction: discord.Interaction):
        if not await self._check(interaction):
            return
        cancel_maintenance(self.mid)
        await refresh_maintenance_message(self.mid)
        self.build()
        await interaction.response.edit_message(view=self)


@bot.tree.command(name="baotri", description="(Admin) Đăng thông báo bảo trì có thanh tiến độ tự cập nhật")
@app_commands.describe(
    ten="Tiêu đề, vd: Bảo trì máy chủ Nghịch Thủy Hàn",
    thoi_luong="Thời lượng dự kiến (phút)",
    bat_dau="Giờ bắt đầu: HH:MM hoặc dd/mm HH:MM (bỏ trống = ngay bây giờ)",
    noi_dung="Nội dung chi tiết, vd: cập nhật phiên bản, sửa lỗi (không bắt buộc)",
    tag="Role cần tag khi đăng thông báo (không bắt buộc)",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def baotri(
    interaction: discord.Interaction,
    ten: str,
    thoi_luong: app_commands.Range[int, 1, 1440],
    bat_dau: str = "",
    noi_dung: str = "",
    tag: discord.Role = None,
):
    if get_active_maintenance():
        await interaction.response.send_message(
            "Đang có một đợt bảo trì chưa kết thúc. Gõ `/baotri_quanly` để hoàn tất hoặc hủy nó trước.",
            ephemeral=True,
        )
        return
    start = parse_start_time(bat_dau)
    if start is None:
        await interaction.response.send_message(
            "Giờ bắt đầu chưa đúng. Ví dụ: `21:30`, `28/10 21:30`, hoặc bỏ trống để bắt đầu ngay.",
            ephemeral=True,
        )
        return

    cur = db.execute(
        """
        INSERT INTO maintenance (title, note, start_ts, end_ts, tag_role_id, created_by)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ten.strip(), noi_dung.strip(), start, start + thoi_luong * 60, tag.id if tag else None, interaction.user.id),
    )
    db.commit()
    mid = cur.lastrowid

    await interaction.response.send_message(view=build_maintenance_layout(get_maintenance(mid)))
    msg = await interaction.original_response()
    db.execute(
        "UPDATE maintenance SET channel_id = ?, message_id = ? WHERE id = ?",
        (msg.channel.id, msg.id, mid),
    )
    db.commit()
    await interaction.followup.send(view=MaintenancePanel(mid), ephemeral=True)


@bot.tree.command(name="baotri_quanly", description="(Admin) Mở bảng điều khiển bảo trì: gia hạn, hoàn tất sớm, hủy")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def baotri_quanly(interaction: discord.Interaction):
    row = get_active_maintenance() or get_latest_maintenance()
    if not row:
        await interaction.response.send_message("Chưa có đợt bảo trì nào.", ephemeral=True)
        return
    await interaction.response.send_message(view=MaintenancePanel(row["id"]), ephemeral=True)
