import asyncio
import json
import re
import secrets
import time
from datetime import datetime

import discord
from discord import app_commands

from nth.client import bot, is_guild_admin, resolve_guild, simple_layout
from nth.config import VN, fold
from nth.db import DBIntegrityError, PRIMARY_MEMBER_SQL, db

DRAW_CATEGORIES = [
    ("buff", "Buff"),
    ("dps", "DPS"),
    ("tank", "Tank"),
    ("vat_tu", "Nhặt vật tư"),
    ("pha_tru", "Phá trụ"),
]
TOP_N = 5

RULES_NOTE = (
    "-# Thể lệ: sau mỗi trận **thắng** bang chiến, quay ngẫu nhiên trong những người nằm trong "
    "top 5 Buff, DPS, Tank, Nhặt vật tư và Phá trụ. Kết quả được công khai, lưu lại cùng danh sách "
    "người tham gia quay và **không thể chỉnh sửa**."
)


def parse_names(text: str) -> list:
    """Tách tên theo dòng / dấu phẩy, bỏ số thứ tự đầu dòng (vd '1. Tên'), bỏ tên trùng."""
    out, seen = [], set()
    for part in re.split(r"[\n,;]+", text or ""):
        name = re.sub(r"^\s*\d{1,2}\s*[\.\)\-:]\s+", "", part)
        name = " ".join(name.split())
        if name and fold(name) not in seen:
            seen.add(fold(name))
            out.append(name)
    return out


def match_member(name: str):
    """Khớp tên với danh sách bang (không phân biệt dấu / hoa thường / khoảng trắng)."""
    rows = db.execute("SELECT ign, discord_id FROM members").fetchall()
    exact = [r for r in rows if r["ign"].lower() == name.lower()]
    if len(exact) == 1:
        return exact[0]
    key = fold(name).replace(" ", "")
    hits = [r for r in rows if fold(r["ign"]).replace(" ", "") == key]
    return hits[0] if len(hits) == 1 else None


def resolve_categories(cat_names: dict):
    """Trả về (kết quả theo hạng mục, danh sách người tham gia quay đã gộp trùng, có vượt 5 tên không)."""
    resolved, people, over = {}, {}, False
    for key, _label in DRAW_CATEGORIES:
        names = cat_names.get(key, [])
        if len(names) > TOP_N:
            over = True
        resolved[key] = []
        for n in names[:TOP_N]:
            m = match_member(n)
            display = m["ign"] if m else n
            did = m["discord_id"] if m else None
            resolved[key].append({"name": display, "matched": bool(m), "discord_id": did})
            pk = ("m:" if m else "r:") + fold(display).replace(" ", "")
            p = people.setdefault(
                pk, {"name": display, "discord_id": did, "matched": bool(m), "cats": []}
            )
            if key not in p["cats"]:
                p["cats"].append(key)
    return resolved, list(people.values()), over


def rsvp_pool(event_id: int) -> list:
    """Nếu chưa có dữ liệu top: lấy những người đã bấm Tham gia (mỗi người 1 nhân vật lực chiến cao nhất)."""
    rows = db.execute(
        f"""
        SELECT m.ign, m.discord_id FROM rsvp r
        JOIN ({PRIMARY_MEMBER_SQL}) m ON m.discord_id = r.discord_id
        WHERE r.event_id = ? AND r.status = 'yes'
        ORDER BY m.ign
        """,
        (event_id,),
    ).fetchall()
    return [
        {"name": r["ign"], "discord_id": r["discord_id"], "matched": True, "cats": ["rsvp"]}
        for r in rows
    ]


def save_draw(event, user_id: int, resolved: dict, pool: list, winners: list) -> int:
    cats = {k: [x["name"] for x in v] for k, v in resolved.items() if v}
    cur = db.execute(
        """
        INSERT INTO lottery_draws
            (event_id, event_title, drawn_at, drawn_by, num_cards, categories, pool, winners)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event["id"] if event else None,
            event["title"] if event else "",
            int(time.time()),
            user_id,
            len(winners),
            json.dumps(cats, ensure_ascii=False),
            json.dumps(pool, ensure_ascii=False),
            json.dumps(winners, ensure_ascii=False),
        ),
    )
    db.commit()
    return cur.lastrowid


def build_draw_layout(row) -> discord.ui.LayoutView:
    cats = json.loads(row["categories"])
    pool = json.loads(row["pool"])
    winners = json.loads(row["winners"])

    box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
    box.add_item(discord.ui.TextDisplay("## Kết Quả Quay Thẻ Tháng"))
    head = []
    if row["event_title"]:
        head.append(f"**{row['event_title']}**")
    head.append(f"<t:{row['drawn_at']}:F>")
    head.append(f"Lượt quay **#{row['id']}** · **{row['num_cards']}** thẻ trong **{len(pool)}** người tham gia quay")
    box.add_item(discord.ui.TextDisplay("\n".join(head)))
    box.add_item(discord.ui.Separator())

    win_lines = []
    for w in winners:
        if w.get("discord_id"):
            win_lines.append(f"- <@{w['discord_id']}> · **{w['name']}**")
        else:
            win_lines.append(f"- **{w['name']}** *(chưa liên kết Discord)*")
    box.add_item(discord.ui.TextDisplay("### Trúng Thẻ Tháng\n" + "\n".join(win_lines)))
    box.add_item(discord.ui.Separator())

    winset = {w["name"] for w in winners}
    lines = []
    for key, label in DRAW_CATEGORIES:
        names = cats.get(key, [])
        if names:
            lines.append(f"**{label}:** " + ", ".join(f"**{n}**" if n in winset else n for n in names))
    if not lines:
        lines.append(
            "**Người đã bấm Tham gia:** "
            + ", ".join(f"**{p['name']}**" if p["name"] in winset else p["name"] for p in pool)
        )
    box.add_item(discord.ui.TextDisplay("### Danh Sách Tham Gia Quay\n" + "\n".join(lines)))
    box.add_item(discord.ui.TextDisplay(RULES_NOTE + "\n-# Kết quả không thể chỉnh sửa."))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)
    return view


def rolling_layout(name: str, total: int) -> discord.ui.LayoutView:
    return simple_layout(
        f"## Đang Quay Thẻ Tháng...\n# {name}\n-# Đang chọn ngẫu nhiên trong {total} người...",
        0xF1C40F,
        timeout=None,
    )


class DrawPreviewLayout(discord.ui.LayoutView):
    """Bước xem trước (chỉ admin thấy): kiểm tra tên rồi mới bấm Quay."""

    def __init__(self, event, so_the, channel_id, resolved, pool, over, source="top"):
        super().__init__(timeout=900)
        self.event = event
        self.so_the = so_the
        self.channel_id = channel_id
        self.resolved = resolved
        self.pool = pool
        self.source = source
        self.busy = False

        box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
        box.add_item(discord.ui.TextDisplay("## Xem Trước Danh Sách Quay Thẻ Tháng"))
        box.add_item(
            discord.ui.TextDisplay(
                f"**{event['title']}**" if event else "*Không gắn với sự kiện nào*"
            )
        )
        box.add_item(discord.ui.Separator())

        lines = []
        if source == "rsvp":
            lines.append(
                "**Nguồn:** những người đã bấm **Tham gia** (chưa nhập dữ liệu top)\n"
                + (", ".join(p["name"] for p in pool[:60]) or "*(trống)*")
            )
        else:
            for key, label in DRAW_CATEGORIES:
                items = resolved.get(key, [])
                shown = ", ".join(
                    x["name"] if x["matched"] else f"{x['name']} (?)"
                    for x in items
                )
                lines.append(f"**{label}:** {shown or '*(trống)*'}")
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
        box.add_item(discord.ui.Separator())

        k = min(so_the, len(pool))
        notes = [f"**{len(pool)} người** tham gia quay (đã gộp người trùng) · Quay **{k}** thẻ"]
        if source == "top" and any(not x["matched"] for v in resolved.values() for x in v):
            notes.append("`(?)` = tên không có trong danh sách bang, vẫn được tính vào vòng quay. Kiểm tra chính tả nếu cần.")
        if over:
            notes.append(f"Mỗi hạng mục chỉ lấy {TOP_N} tên đầu tiên.")
        if so_the > len(pool):
            notes.append(f"Số thẻ ({so_the}) nhiều hơn số người, bot sẽ chỉ quay {k} thẻ.")
        notes.append("-# Quay xong **không thể chỉnh sửa hay quay lại**. Hãy kiểm tra kỹ rồi mới bấm.")
        box.add_item(discord.ui.TextDisplay("\n".join(notes)))

        btn_go = discord.ui.Button(
            label="Quay ngay", style=discord.ButtonStyle.success, disabled=(len(pool) == 0)
        )
        btn_go.callback = self.on_go
        btn_cancel = discord.ui.Button(label="Hủy", style=discord.ButtonStyle.secondary)
        btn_cancel.callback = self.on_cancel
        row = discord.ui.ActionRow()
        row.add_item(btn_go)
        row.add_item(btn_cancel)
        box.add_item(row)
        self.add_item(box)

    async def on_cancel(self, interaction: discord.Interaction):
        await interaction.response.edit_message(view=simple_layout("Đã hủy, chưa quay thưởng."))

    async def on_go(self, interaction: discord.Interaction):
        guild = resolve_guild(interaction)
        if not guild or not await is_guild_admin(guild, interaction.user.id):
            await interaction.response.send_message("Chỉ Quản trị viên mới được quay thưởng.", ephemeral=True)
            return
        if self.busy:
            await interaction.response.send_message("Đang quay rồi, vui lòng chờ.", ephemeral=True)
            return
        self.busy = True
        await interaction.response.edit_message(
            view=simple_layout("Đang quay... kết quả sẽ hiện ở kênh chat.", 0xF1C40F)
        )

        rng = secrets.SystemRandom()
        winners = rng.sample(self.pool, min(self.so_the, len(self.pool)))
        try:
            draw_id = save_draw(self.event, interaction.user.id, self.resolved, self.pool, winners)
        except DBIntegrityError:
            await interaction.edit_original_response(
                view=simple_layout("Bang chiến này đã quay thưởng rồi. Xem lại bằng `/lich_su_quay`.", 0xE67E22)
            )
            return
        row = db.execute("SELECT * FROM lottery_draws WHERE id = ?", (draw_id,)).fetchone()
        final = build_draw_layout(row)
        names = [p["name"] for p in self.pool]

        try:
            channel = bot.get_channel(self.channel_id) or await bot.fetch_channel(self.channel_id)
            msg = await channel.send(view=rolling_layout(rng.choice(names), len(names)))
            for _ in range(4):
                await asyncio.sleep(1.2)
                await msg.edit(view=rolling_layout(rng.choice(names), len(names)))
            await asyncio.sleep(1.2)
            await msg.edit(view=final)
            await interaction.edit_original_response(
                view=simple_layout(f"Đã quay xong lượt **#{draw_id}** và công bố ở <#{self.channel_id}>.", 0x2ECC71)
            )
        except (discord.HTTPException, AttributeError):
            await interaction.edit_original_response(view=final)


class DrawDataModal(discord.ui.Modal):
    def __init__(self, event, so_the, channel_id):
        super().__init__(title="Dữ liệu sau bang chiến")
        self.event = event
        self.so_the = so_the
        self.channel_id = channel_id
        self.text_inputs = {}
        for key, label in DRAW_CATEGORIES:
            ti = discord.ui.TextInput(
                label=f"Top 5 {label}",
                style=discord.TextStyle.paragraph,
                required=False,
                max_length=500,
                placeholder="Mỗi dòng một tên nhân vật (tối đa 5)",
            )
            self.text_inputs[key] = ti
            self.add_item(ti)

    async def on_submit(self, interaction: discord.Interaction):
        cat_names = {k: parse_names(ti.value) for k, ti in self.text_inputs.items()}
        if any(cat_names.values()):
            resolved, pool, over = resolve_categories(cat_names)
            source = "top"
        elif self.event:
            resolved, over, source = {}, False, "rsvp"
            pool = rsvp_pool(self.event["id"])
            if not pool:
                await interaction.response.send_message(
                    "Bạn chưa nhập dữ liệu top và cũng chưa có ai bấm Tham gia sự kiện này.",
                    ephemeral=True,
                )
                return
        else:
            await interaction.response.send_message("Bạn chưa nhập tên nào.", ephemeral=True)
            return
        await interaction.response.send_message(
            view=DrawPreviewLayout(self.event, self.so_the, self.channel_id, resolved, pool, over, source),
            ephemeral=True,
        )


@bot.tree.command(
    name="quay_thuong",
    description="(Admin) Quay thẻ tháng sau bang chiến: nhập top 5 từng hạng mục rồi quay ngẫu nhiên",
)
@app_commands.describe(
    su_kien="Bang chiến vừa diễn ra (bỏ trống = bang chiến gần nhất)",
    so_the="Số thẻ tháng cần quay (mặc định 1)",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def quay_thuong(
    interaction: discord.Interaction,
    su_kien: int = None,
    so_the: app_commands.Range[int, 1, 25] = 1,
):
    if su_kien is None:
        ev = db.execute(
            "SELECT * FROM events WHERE start_ts <= ? ORDER BY start_ts DESC LIMIT 1", (int(time.time()),)
        ).fetchone() or db.execute("SELECT * FROM events ORDER BY start_ts DESC LIMIT 1").fetchone()
    else:
        ev = db.execute("SELECT * FROM events WHERE id = ?", (su_kien,)).fetchone()
        if not ev:
            await interaction.response.send_message("Không tìm thấy sự kiện này.", ephemeral=True)
            return
    if ev and db.execute("SELECT 1 FROM lottery_draws WHERE event_id = ?", (ev["id"],)).fetchone():
        await interaction.response.send_message(
            f"**{ev['title']}** đã quay thưởng rồi (kết quả không thể sửa). Xem lại bằng `/lich_su_quay`.",
            ephemeral=True,
        )
        return
    await interaction.response.send_modal(DrawDataModal(ev, so_the, interaction.channel_id))


@quay_thuong.autocomplete("su_kien")
async def quay_thuong_event_autocomplete(interaction: discord.Interaction, current: str):
    rows = db.execute("SELECT id, title, start_ts FROM events ORDER BY start_ts DESC LIMIT 25").fetchall()
    out = []
    for r in rows:
        d = datetime.fromtimestamp(r["start_ts"], VN).strftime("%d/%m")
        label = f"#{r['id']} · {r['title']} · {d}"
        if current and current.lower() not in label.lower():
            continue
        out.append(app_commands.Choice(name=label[:100], value=r["id"]))
    return out


@bot.tree.command(name="lich_su_quay", description="Xem lịch sử các lượt quay thẻ tháng (kết quả không thể chỉnh sửa)")
@app_commands.describe(luot="Số lượt quay muốn xem chi tiết (bỏ trống để xem danh sách)")
async def lich_su_quay(interaction: discord.Interaction, luot: int = None):
    if luot is not None:
        row = db.execute("SELECT * FROM lottery_draws WHERE id = ?", (luot,)).fetchone()
        if not row:
            await interaction.response.send_message("Không có lượt quay này.", ephemeral=True)
            return
        await interaction.response.send_message(view=build_draw_layout(row), ephemeral=True)
        return

    rows = db.execute("SELECT * FROM lottery_draws ORDER BY id DESC LIMIT 10").fetchall()
    if not rows:
        await interaction.response.send_message("Chưa có lượt quay nào.", ephemeral=True)
        return
    lines = []
    for r in rows:
        names = ", ".join(w["name"] for w in json.loads(r["winners"]))
        lines.append(f"**#{r['id']}** · <t:{r['drawn_at']}:d> · {r['event_title'] or 'Bang chiến'} · Trúng: **{names}**")
    view = simple_layout(
        "## Lịch Sử Quay Thẻ Tháng\n"
        + "\n".join(lines)
        + "\n-# Gõ `/lich_su_quay luot:<số>` để xem danh sách tham gia quay của từng lượt.",
        0xF1C40F,
        timeout=180,
    )
    await interaction.response.send_message(view=view, ephemeral=True)
