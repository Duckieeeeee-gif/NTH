import sqlite3
import time
from datetime import datetime, timedelta

import discord
from discord import app_commands
from discord.ext import tasks

from nth.client import bot, get_main_guild, make_close_button
from nth.config import VN
from nth.db import PRIMARY_MEMBER_SQL, db, get_setting, set_setting, upsert_rsvp
from nth.sects import sect_badge
from nth.services.backup import send_backup_to_admin
from nth.services.roles import sect_roles_enabled, sync_all_sect_roles
from nth.ui.picker import InteractiveMemberPicker, SearchNameModal

ROSTER_MAX_LINES = 40
ROSTER_PAGE_BUDGET = 2800
PING_CHUNK = 45
PING_COOLDOWN = 600


def next_saturday_20h() -> datetime:
    now_vn = datetime.now(VN)
    days_ahead = (5 - now_vn.weekday()) % 7
    target = (now_vn + timedelta(days=days_ahead)).replace(
        hour=20, minute=0, second=0, microsecond=0
    )
    if target <= now_vn:
        target += timedelta(days=7)
    return target


def detailed_rsvp_list(event_id: int, status: str) -> list[sqlite3.Row]:
    if status == "pending":
        return db.execute(
            """
            SELECT ign, clazz, power, level, discord_id, ntk_partner FROM members
            WHERE discord_id IS NULL
               OR discord_id NOT IN (SELECT discord_id FROM rsvp WHERE event_id = ?)
            ORDER BY power DESC, ign ASC
            """,
            (event_id,),
        ).fetchall()
    return db.execute(
        f"""
        SELECT m.ign, m.clazz, m.power, m.level, m.discord_id, m.ntk_partner, r.note, r.mode
        FROM rsvp r
        JOIN ({PRIMARY_MEMBER_SQL}) m ON m.discord_id = r.discord_id
        WHERE r.event_id = ? AND r.status = ?
        ORDER BY m.power DESC, m.ign ASC
        """,
        (event_id, status),
    ).fetchall()


def event_stats(event_id: int) -> dict:
    ev = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    ts = int(time.time())
    start = ev["start_ts"]
    end = start + ev["duration"] * 60

    if ev["closed"] or ts >= end:
        status, color = "**ĐÃ KẾT THÚC**", 0x95A5A6
    elif ts >= start:
        status, color = "**ĐANG KHAI CHIẾN**", 0xE74C3C
    else:
        status, color = "**ĐANG MỞ ĐIỂM DANH**", 0x2ECC71

    yes_rows = detailed_rsvp_list(event_id, "yes")
    late_rows = detailed_rsvp_list(event_id, "late")

    yes = len(yes_rows)
    late = len(late_rows)
    going = list(yes_rows) + list(late_rows)
    pvp = sum(1 for r in going if r["mode"] == "pvp")
    pve = sum(1 for r in going if r["mode"] == "pve")
    no_mode = len(going) - pvp - pve

    when = f"{status}\n**Thời gian:** <t:{start}:F> – <t:{end}:t>"
    if ts < start:
        when += f"  *(Khai chiến <t:{start}:R>)*"

    return {
        "title": ev["title"],
        "color": color,
        "when": when,
        "yes_line": f"### Tham gia: **{yes}/{ev['capacity']}**",
        "mode_line": (
            "### Bạn đánh PVP hay PVE?\n"
            f"**PVP** `{pvp}`   ·   **PVE (Đẩy trụ)** `{pve}`   ·   Chưa chọn `{no_mode}`"
        ),
        "late_line": f"**Đi trễ / Dự bị:** `{late}` người",
    }


def roster_line(i: int, r, mark_unlinked: bool = False) -> str:
    badge = sect_badge(r["clazz"])
    ntk = f" · NTK `{r['ntk_partner']}`" if r["ntk_partner"] else ""
    flag = " *(chưa báo danh)*" if (mark_unlinked and not r["discord_id"]) else ""
    mode = r["mode"] if "mode" in r.keys() else ""
    mode_tag = {"pvp": " `PVP`", "pve": " `PVE`"}.get(mode, "")
    return f"`{i:>2}.` {badge} **{r['ign']}** (`{r['power'] // 1000}k`){mode_tag}{ntk}{flag}"


def paginate_roster(rows, budget: int = ROSTER_PAGE_BUDGET, mark_unlinked: bool = False) -> list:
    """Chia danh sách thành các trang theo số ký tự, giữ số thứ tự liên tục."""
    pages, cur, size = [], [], 0
    for i, r in enumerate(rows, start=1):
        line = roster_line(i, r, mark_unlinked)
        if cur and (size + len(line) + 1 > budget or len(cur) >= ROSTER_MAX_LINES):
            pages.append(cur)
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        pages.append(cur)
    return pages or [[]]


class RosterLayout(discord.ui.LayoutView):
    """Danh sách quân số đầy đủ, có tab (Tham gia / Dự bị / Vắng / Chưa tích dấu) và chuyển trang."""

    TABS = [
        ("yes", "Tham gia", "Tham Gia Chính Thức"),
        ("late", "Dự bị", "Đi Trễ / Dự Bị"),
        ("no", "Vắng", "Báo Vắng"),
        ("pending", "Chưa tích dấu", "Chưa Tích Dấu"),
    ]

    def __init__(self, event_id: int, tab: str = "yes", page: int = 0):
        super().__init__(timeout=600)
        self.event_id = event_id
        self.tab = tab
        self.page = page
        self.build()

    def build(self):
        self.clear_items()
        ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
        box = discord.ui.Container(accent_colour=discord.Colour(0x3498DB))
        if not ev:
            box.add_item(discord.ui.TextDisplay("Sự kiện không còn tồn tại."))
            close_row = discord.ui.ActionRow()
            close_row.add_item(make_close_button(self))
            box.add_item(close_row)
            self.add_item(box)
            return

        data = {k: detailed_rsvp_list(self.event_id, k) for k, _, _ in self.TABS}
        rows = data[self.tab]
        pages = paginate_roster(rows, mark_unlinked=(self.tab == "pending"))
        self.page = max(0, min(self.page, len(pages) - 1))

        box.add_item(discord.ui.TextDisplay(f"## Quân Số Bang Chiến — {ev['title']}"))

        tab_row = discord.ui.ActionRow()
        for key, label, _full in self.TABS:
            count = f"{len(data[key])}/{ev['capacity']}" if key == "yes" else str(len(data[key]))
            btn = discord.ui.Button(
                label=f"{label} ({count})",
                style=discord.ButtonStyle.primary if key == self.tab else discord.ButtonStyle.secondary,
            )
            btn.callback = self.make_tab(key)
            tab_row.add_item(btn)
        box.add_item(tab_row)
        box.add_item(discord.ui.Separator())

        full = next(f for k, _l, f in self.TABS if k == self.tab)
        head = f"### {full} · {len(rows)} người"
        if len(pages) > 1:
            head += f" · trang {self.page + 1}/{len(pages)}"
        body = "\n".join(pages[self.page]) or "*Chưa có ai*"
        box.add_item(discord.ui.TextDisplay(f"{head}\n{body}"))
        if self.tab == "pending":
            box.add_item(discord.ui.TextDisplay("-# `(chưa báo danh)` = chưa liên kết Discord (bot chưa tag nhắc nhở được)"))

        if len(pages) > 1:
            sec = discord.ButtonStyle.secondary
            nav = discord.ui.ActionRow()
            first = discord.ui.Button(label="<<", style=sec, disabled=(self.page == 0))
            prev = discord.ui.Button(label="<", style=sec, disabled=(self.page == 0))
            ind = discord.ui.Button(label=f"{self.page + 1}/{len(pages)}", style=discord.ButtonStyle.primary, disabled=True)
            nxt = discord.ui.Button(label=">", style=sec, disabled=(self.page >= len(pages) - 1))
            last = discord.ui.Button(label=">>", style=sec, disabled=(self.page >= len(pages) - 1))
            first.callback = self.make_goto(lambda: 0)
            prev.callback = self.make_goto(lambda: self.page - 1)
            nxt.callback = self.make_goto(lambda: self.page + 1)
            last.callback = self.make_goto(lambda: len(pages) - 1)
            for b in (first, prev, ind, nxt, last):
                nav.add_item(b)
            box.add_item(nav)

        close_row = discord.ui.ActionRow()
        close_row.add_item(make_close_button(self))
        box.add_item(close_row)
        self.add_item(box)

    def make_tab(self, key: str):
        async def cb(interaction: discord.Interaction):
            self.tab, self.page = key, 0
            self.build()
            await interaction.response.edit_message(view=self)
        return cb

    def make_goto(self, target):
        async def cb(interaction: discord.Interaction):
            self.page = target()
            self.build()
            await interaction.response.edit_message(view=self)
        return cb


def build_ping_messages(title: str, start_ts: int, jump_url: str, mentions: list, unlinked_count: int) -> list:
    """Chia danh sách tag thành các tin nhắn gửi ra kênh."""
    chunks = [mentions[i : i + PING_CHUNK] for i in range(0, len(mentions), PING_CHUNK)]
    msgs = []
    for i, chunk in enumerate(chunks):
        text = ""
        if i == 0:
            text += f"**NHẮC NHỞ TÍCH DẤU · {title}**\n"
        text += " ".join(chunk)
        if i == len(chunks) - 1:
            text += (
                f"\n\nBang chiến bắt đầu <t:{start_ts}:R>. "
                f"Mọi người bấm **Tham gia** hoặc **Báo vắng** trên bảng sự kiện: {jump_url}"
            )
            if unlinked_count:
                text += (
                    f"\n-# Còn {unlinked_count} nhân vật chưa báo danh Discord nên bot chưa tag được, "
                    "hãy bấm **Báo danh** trên bảng sự kiện."
                )
        msgs.append(text)
    return msgs


async def handle_click(interaction: discord.Interaction, event_id: int, key: str):
    ev = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if not ev:
        await interaction.response.send_message("Sự kiện không còn tồn tại.", ephemeral=True)
        return
    uid = interaction.user.id

    if key == "baodanh_ui":
        picker = InteractiveMemberPicker(uid, mode="baodanh", event_id=event_id, build_immediately=False)
        await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))
        return

    if key == "ntk_ui":
        me = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1", (uid,)
        ).fetchone()
        if not me:
            picker = InteractiveMemberPicker(uid, mode="baodanh", event_id=event_id, build_immediately=False)
            await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))
            return
        ntk_picker = InteractiveMemberPicker(uid, mode="ntk", event_id=event_id, build_immediately=False)
        await interaction.response.send_modal(SearchNameModal(ntk_picker, is_initial=True))
        return

    if key == "list":
        await interaction.response.send_message(view=RosterLayout(event_id), ephemeral=True)
        return

    if key == "ping":
        if not interaction.permissions.manage_guild:
            await interaction.response.send_message(
                "Chỉ Quản trị viên mới sử dụng được tính năng nhắc nhở này.", ephemeral=True
            )
            return
        if ev["closed"] or int(time.time()) >= ev["start_ts"] + ev["duration"] * 60:
            await interaction.response.send_message(
                "Sự kiện này đã kết thúc, không cần nhắc nữa.", ephemeral=True
            )
            return

        last = int(get_setting(f"ping_last_{event_id}", "0") or 0)
        wait = PING_COOLDOWN - (int(time.time()) - last)
        if wait > 0:
            await interaction.response.send_message(
                f"Bot vừa tag nhắc nhở <t:{last}:R>. Để tránh làm phiền mọi người, "
                f"hãy chờ thêm khoảng **{wait // 60 + 1} phút** rồi bấm lại.",
                ephemeral=True,
            )
            return

        pend_rows = detailed_rsvp_list(event_id, "pending")
        mentions = list(dict.fromkeys(f"<@{r['discord_id']}>" for r in pend_rows if r["discord_id"]))
        unlinked = [r["ign"] for r in pend_rows if not r["discord_id"]]
        if not mentions:
            await interaction.response.send_message(
                "Không có ai để tag: những người chưa tích dấu đều chưa báo danh Discord "
                "(hoặc tất cả đã tích dấu rồi).",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        msgs = build_ping_messages(
            ev["title"], ev["start_ts"], interaction.message.jump_url, mentions, len(unlinked)
        )
        allowed = discord.AllowedMentions(users=True, roles=False, everyone=False)
        sent = 0
        try:
            for i, text in enumerate(msgs):
                await interaction.channel.send(
                    text,
                    allowed_mentions=allowed,
                    reference=interaction.message if i == 0 else None,
                    mention_author=False,
                )
                sent += 1
        except discord.HTTPException:
            pass
        if sent:
            set_setting(f"ping_last_{event_id}", str(int(time.time())))

        view = discord.ui.LayoutView(timeout=180)
        box = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71 if sent == len(msgs) else 0xE74C3C))
        if sent == len(msgs):
            box.add_item(discord.ui.TextDisplay(f"## Bot đã tag nhắc nhở {len(mentions)} người"))
        else:
            box.add_item(
                discord.ui.TextDisplay(
                    "## Bot chưa gửi được hết tin nhắn\n"
                    "Hãy kiểm tra bot có quyền **Gửi tin nhắn** và **Gắn thẻ** trong kênh này."
                )
            )
        if unlinked:
            box.add_item(discord.ui.Separator())
            box.add_item(
                discord.ui.TextDisplay(
                    f"**Chưa báo danh Discord, bot chưa tag được ({len(unlinked)}):** "
                    + ", ".join(unlinked[:35])
                )
            )
        close_row = discord.ui.ActionRow()
        close_row.add_item(make_close_button(view))
        box.add_item(close_row)
        view.add_item(box)
        await interaction.followup.send(view=view, ephemeral=True)
        return

    if ev["closed"] or int(time.time()) >= ev["start_ts"] + ev["duration"] * 60:
        await interaction.response.send_message("Sự kiện Bang Chiến này đã kết thúc.", ephemeral=True)
        return

    member = db.execute(
        "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1", (uid,)
    ).fetchone()
    if not member:
        picker = InteractiveMemberPicker(
            uid, mode="baodanh", event_id=event_id, auto_rsvp_status=key, build_immediately=False
        )
        await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))
        return

    if key in ("pvp", "pve"):
        cur = db.execute(
            "SELECT status, mode FROM rsvp WHERE event_id = ? AND discord_id = ?", (event_id, uid)
        ).fetchone()
        label = "PVP" if key == "pvp" else "PVE (Đẩy trụ)"
        if cur and cur["status"] in ("yes", "late"):
            new_mode = "" if cur["mode"] == key else key
            db.execute(
                "UPDATE rsvp SET mode = ?, updated_at = ? WHERE event_id = ? AND discord_id = ?",
                (new_mode, int(time.time()), event_id, uid),
            )
            msg = f"Bạn đã chọn **{label}**." if new_mode else f"Đã bỏ chọn **{label}**."
        else:
            yes_count = db.execute(
                "SELECT COUNT(*) FROM rsvp WHERE event_id = ? AND status = 'yes'", (event_id,)
            ).fetchone()[0]
            status = "yes" if yes_count < ev["capacity"] else "late"
            upsert_rsvp(event_id, uid, status, mode=key)
            msg = f"Bạn đã chọn **{label}** và được ghi danh **" + (
                "Tham gia**." if status == "yes" else "Đi trễ / Dự bị** (đội chính đã đủ người)."
            )
        db.commit()
        await interaction.response.edit_message(view=EventLayout(event_id))
        await interaction.followup.send(msg, ephemeral=True)
        return

    old = db.execute(
        "SELECT status FROM rsvp WHERE event_id = ? AND discord_id = ?", (event_id, uid)
    ).fetchone()

    if old and old["status"] == key:
        hint = {
            "yes": "Bạn **đã Tham gia** rồi. Nếu không đi được, hãy bấm **Báo vắng**.",
            "late": "Bạn **đã đăng ký Đi trễ / Dự bị** rồi. Muốn đổi, hãy bấm **Tham gia** hoặc **Báo vắng**.",
            "no": "Bạn **đã Báo vắng** rồi. Nếu đi được, hãy bấm **Tham gia**.",
        }.get(key, "Bạn đã chọn trạng thái này rồi.")
        await interaction.response.send_message(hint, ephemeral=True)
        return

    if key == "yes":
        yes_count = db.execute(
            "SELECT COUNT(*) FROM rsvp WHERE event_id = ? AND status = 'yes'", (event_id,)
        ).fetchone()[0]
        if yes_count >= ev["capacity"]:
            await interaction.response.send_message(
                f"Đội hình chính thức đã đủ **{ev['capacity']}/{ev['capacity']}** người. "
                "Bạn hãy bấm nút **Đi trễ / Dự bị** để vào danh sách chờ.",
                ephemeral=True,
            )
            return

    upsert_rsvp(event_id, uid, key)
    db.commit()
    await interaction.response.edit_message(view=EventLayout(event_id))


def make_button(event_id: int, key: str, label: str, style: discord.ButtonStyle, disabled: bool = False):
    btn = discord.ui.Button(
        label=label,
        style=style,
        custom_id=f"ev:{event_id}:{key}",
        disabled=disabled,
    )

    async def callback(interaction: discord.Interaction):
        await handle_click(interaction, event_id, key)

    btn.callback = callback
    return btn


class EventLayout(discord.ui.LayoutView):
    """Bảng điểm danh Bang Chiến Thứ 7 (Components V2)."""

    def __init__(self, event_id: int, disabled: bool = False):
        super().__init__(timeout=None)
        s = event_stats(event_id)

        box = discord.ui.Container(accent_colour=discord.Colour(s["color"]))
        box.add_item(discord.ui.TextDisplay(f"## {s['title']}"))
        box.add_item(discord.ui.TextDisplay(s["when"]))
        box.add_item(discord.ui.Separator())

        box.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(s["yes_line"]),
                accessory=make_button(event_id, "yes", "Tham gia", discord.ButtonStyle.success, disabled),
            )
        )
        box.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(s["late_line"]),
                accessory=make_button(event_id, "late", "Dự bị", discord.ButtonStyle.primary, disabled),
            )
        )
        box.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay("-# Không đi được thì bấm **Báo vắng** để quản lý nắm quân số nhé."),
                accessory=make_button(event_id, "no", "Báo vắng", discord.ButtonStyle.danger, disabled),
            )
        )
        box.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay("-# Có **Nhất Tuyến Khiên**? Chọn người đi cùng để xếp chung đội."),
                accessory=make_button(event_id, "ntk_ui", "Chọn NTK", discord.ButtonStyle.secondary, disabled),
            )
        )
        box.add_item(discord.ui.Separator())

        box.add_item(discord.ui.TextDisplay(s["mode_line"]))
        mode_row = discord.ui.ActionRow()
        mode_row.add_item(make_button(event_id, "pvp", "PVP", discord.ButtonStyle.danger, disabled))
        mode_row.add_item(make_button(event_id, "pve", "PVE (Đẩy trụ)", discord.ButtonStyle.success, disabled))
        box.add_item(mode_row)
        box.add_item(discord.ui.Separator())

        row = discord.ui.ActionRow()
        row.add_item(make_button(event_id, "baodanh_ui", "Báo danh", discord.ButtonStyle.success))
        row.add_item(make_button(event_id, "list", "Danh sách quân số", discord.ButtonStyle.primary))
        row.add_item(make_button(event_id, "ping", "Tag nhắc nhở", discord.ButtonStyle.secondary))
        box.add_item(row)

        box.add_item(
            discord.ui.TextDisplay(
                f"-# Sự kiện #{event_id} · Nghịch Thủy Hàn Bang Chiến · Đổi ý thì bấm Tham gia / Báo vắng"
            )
        )
        self.add_item(box)


async def refresh_message(ev, closed: bool = False):
    try:
        channel = bot.get_channel(ev["channel_id"]) or await bot.fetch_channel(ev["channel_id"])
        msg = channel.get_partial_message(ev["message_id"])
        await msg.edit(view=EventLayout(ev["id"], disabled=closed))
    except discord.HTTPException:
        pass


@tasks.loop(seconds=60)
async def event_ticker():
    from nth.features.automation import send_monday_weekly_report, send_sunday_dm_prompt

    ts = int(time.time())
    rows = db.execute("SELECT * FROM events WHERE closed = 0 AND message_id IS NOT NULL").fetchall()
    for ev in rows:
        start = ev["start_ts"]
        end = start + ev["duration"] * 60

        if ts >= end:
            db.execute("UPDATE events SET closed = 1, started = 1 WHERE id = ?", (ev["id"],))
            db.commit()
            await refresh_message(ev, closed=True)
        elif ts >= start and not ev["started"]:
            db.execute("UPDATE events SET started = 1 WHERE id = ?", (ev["id"],))
            db.commit()
            await refresh_message(ev)
        elif 0 < (start - ts) <= 1800 and not ev["reminded"]:
            db.execute("UPDATE events SET reminded = 1 WHERE id = ?", (ev["id"],))
            db.commit()
            await refresh_message(ev)

    now_vn = datetime.now(VN)
    iso_year, iso_week, iso_weekday = now_vn.isocalendar()
    week_key = f"{iso_year}-W{iso_week:02d}"
    cur_hm = now_vn.strftime("%H:%M")

    sun_target = get_setting("dm_hour_sun", "21:00")
    if iso_weekday == 7 and cur_hm >= sun_target:
        if get_setting("last_sun_dm_week", "") != week_key:
            ok, _ = await send_sunday_dm_prompt()
            if ok:
                await send_backup_to_admin()
                set_setting("last_sun_dm_week", week_key)

    today = now_vn.strftime("%Y-%m-%d")
    if sect_roles_enabled() and cur_hm >= "05:00" and get_setting("last_sect_sync_day", "") != today:
        set_setting("last_sect_sync_day", today)
        await sync_all_sect_roles(get_main_guild())

    if iso_weekday == 1:
        prev_year, prev_week, _ = (now_vn - timedelta(days=1)).isocalendar()
        prev_key = f"{prev_year}-W{prev_week:02d}"
        if get_setting("last_sun_dm_week", "") != prev_key:
            ok, _ = await send_sunday_dm_prompt()
            if ok:
                await send_backup_to_admin()
                set_setting("last_sun_dm_week", prev_key)

    mon_target = get_setting("report_hour_mon", "08:00")
    if iso_weekday == 1 and cur_hm >= mon_target:
        if get_setting("last_mon_report_week", "") != week_key:
            ok, _ = await send_monday_weekly_report()
            if ok:
                set_setting("last_mon_report_week", week_key)


def _event_autocomplete_choices(current: str) -> list[app_commands.Choice[int]]:
    rows = db.execute(
        """
        SELECT e.id, e.title, e.start_ts, e.closed, COUNT(r.discord_id) AS cnt
        FROM events e
        LEFT JOIN rsvp r ON r.event_id = e.id
        GROUP BY e.id, e.title, e.start_ts, e.closed
        ORDER BY e.start_ts DESC, e.id DESC
        LIMIT 25
        """
    ).fetchall()
    out = []
    for r in rows:
        d = datetime.fromtimestamp(r["start_ts"], VN).strftime("%d/%m")
        flag = "[Đóng]" if r["closed"] else "[Mở]"
        label = f"{flag} #{r['id']} · {r['title']} · {d} ({r['cnt']} lượt)"
        if current and current.lower() not in label.lower():
            continue
        out.append(app_commands.Choice(name=label[:100], value=r["id"]))
    return out


@bot.tree.command(
    name="sukien",
    description="(Admin) Tạo bảng điểm danh Bang Chiến (Mặc định tự chọn 20:00 Thứ 7 tới)",
)
@app_commands.describe(
    ten="Tên sự kiện (Bỏ trống = Tự đặt 'Bang Chiến Thứ 7 (dd/mm)')",
    ngay="Ngày diễn ra: dd/mm/yyyy hoặc dd/mm (Bỏ trống = Tự lấy Thứ 7 gần nhất)",
    gio="Giờ bắt đầu theo giờ VN (Mặc định: 20:00)",
    si_so="Số slot chính thức tối đa (Mặc định: 60)",
    thoi_luong="Thời lượng tính bằng phút (Mặc định: 60)",
    sao_chep_tu="Sao chép danh sách đã báo danh (Tham gia/Dự bị/Vắng/PVP/PVE) từ bảng cũ",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def sukien(
    interaction: discord.Interaction,
    ten: str = None,
    ngay: str = None,
    gio: str = "20:00",
    si_so: app_commands.Range[int, 1, 500] = 60,
    thoi_luong: app_commands.Range[int, 1, 600] = 60,
    sao_chep_tu: int = None,
):
    src_rsvps = []
    if sao_chep_tu is not None:
        src_ev = db.execute("SELECT id FROM events WHERE id = ?", (sao_chep_tu,)).fetchone()
        if not src_ev:
            await interaction.response.send_message(
                "Không tìm thấy sự kiện nguồn để sao chép.", ephemeral=True
            )
            return
        src_rsvps = db.execute(
            "SELECT discord_id, status, note, updated_at, mode FROM rsvp WHERE event_id = ?",
            (sao_chep_tu,),
        ).fetchall()

    default_sat = next_saturday_20h()
    try:
        if ngay:
            try:
                d = datetime.strptime(ngay.strip(), "%d/%m/%Y")
            except ValueError:
                d = datetime.strptime(ngay.strip(), "%d/%m").replace(year=datetime.now(VN).year)
        else:
            d = default_sat

        t = datetime.strptime(gio.strip(), "%H:%M")
        start = d.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0, tzinfo=VN)
    except ValueError:
        await interaction.response.send_message(
            "Sai định dạng thời gian. Ví dụ ngày: `31/10/2026` hoặc `31/10`, giờ: `20:00`.",
            ephemeral=True,
        )
        return

    if not ten:
        ten = f"Bang Chiến Thứ 7 ({start.strftime('%d/%m')})"

    cur = db.execute(
        "INSERT INTO events (title, start_ts, duration, capacity) VALUES (?, ?, ?, ?)",
        (ten, int(start.timestamp()), thoi_luong, si_so),
    )
    eid = cur.lastrowid
    for r in src_rsvps:
        db.execute(
            "INSERT INTO rsvp (event_id, discord_id, status, note, updated_at, mode) VALUES (?, ?, ?, ?, ?, ?)",
            (eid, r["discord_id"], r["status"], r["note"], r["updated_at"], r["mode"]),
        )
    db.commit()

    await interaction.response.send_message(view=EventLayout(eid))
    msg = await interaction.original_response()
    db.execute(
        "UPDATE events SET channel_id = ?, message_id = ? WHERE id = ?",
        (msg.channel.id, msg.id, eid),
    )
    db.commit()
    bot.add_view(EventLayout(eid))


@sukien.autocomplete("sao_chep_tu")
async def sukien_copy_autocomplete(interaction: discord.Interaction, current: str):
    return _event_autocomplete_choices(current)


@bot.tree.command(
    name="danglai_sukien",
    description="(Admin) Đăng lại bảng Bang Chiến thành tin nhắn mới nhưng vẫn giữ nguyên người đã báo danh",
)
@app_commands.describe(
    su_kien="Chọn bảng sự kiện cần đăng lại (Bỏ trống = bảng mới nhất đang mở)",
    xoa_bang_cu="Tự động xóa tin nhắn bảng cũ sau khi đăng bảng mới (Mặc định: Có)",
    ten="Đổi tên sự kiện (Bỏ trống = giữ nguyên)",
    ngay="Đổi ngày: dd/mm/yyyy hoặc dd/mm (Bỏ trống = giữ nguyên)",
    gio="Đổi giờ bắt đầu HH:MM (Bỏ trống = giữ nguyên)",
    si_so="Đổi số slot chính thức (Bỏ trống = giữ nguyên)",
    thoi_luong="Đổi thời lượng phút (Bỏ trống = giữ nguyên)",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def danglai_sukien(
    interaction: discord.Interaction,
    su_kien: int = None,
    xoa_bang_cu: bool = True,
    ten: str = None,
    ngay: str = None,
    gio: str = None,
    si_so: app_commands.Range[int, 1, 500] = None,
    thoi_luong: app_commands.Range[int, 1, 600] = None,
):
    if su_kien is None:
        ev = db.execute(
            "SELECT * FROM events ORDER BY closed ASC, start_ts DESC, id DESC LIMIT 1"
        ).fetchone()
    else:
        ev = db.execute("SELECT * FROM events WHERE id = ?", (su_kien,)).fetchone()
    if not ev:
        await interaction.response.send_message("Không tìm thấy sự kiện để đăng lại.", ephemeral=True)
        return

    old_dt = datetime.fromtimestamp(ev["start_ts"], VN)
    try:
        if ngay:
            try:
                d = datetime.strptime(ngay.strip(), "%d/%m/%Y").date()
            except ValueError:
                d = datetime.strptime(ngay.strip(), "%d/%m").replace(year=old_dt.year).date()
        else:
            d = old_dt.date()
        t = datetime.strptime(gio.strip(), "%H:%M").time() if gio else old_dt.time()
        new_start_ts = int(datetime.combine(d, t, tzinfo=VN).timestamp())
    except ValueError:
        await interaction.response.send_message(
            "Sai định dạng thời gian. Ví dụ ngày: `05/12/2026` hoặc `05/12`, giờ: `20:00`.",
            ephemeral=True,
        )
        return

    eid = ev["id"]
    new_title = ten.strip() if ten else ev["title"]
    new_duration = thoi_luong if thoi_luong is not None else ev["duration"]
    new_capacity = si_so if si_so is not None else ev["capacity"]

    db.execute(
        "UPDATE events SET title = ?, start_ts = ?, duration = ?, capacity = ? WHERE id = ?",
        (new_title, new_start_ts, new_duration, new_capacity, eid),
    )
    db.commit()

    old_channel_id = ev["channel_id"]
    old_message_id = ev["message_id"]
    disabled = bool(ev["closed"])

    await interaction.response.send_message(view=EventLayout(eid, disabled=disabled))
    msg = await interaction.original_response()
    db.execute(
        "UPDATE events SET channel_id = ?, message_id = ? WHERE id = ?",
        (msg.channel.id, msg.id, eid),
    )
    db.commit()
    bot.add_view(EventLayout(eid, disabled=disabled))

    if xoa_bang_cu and old_channel_id and old_message_id and old_message_id != msg.id:
        try:
            old_ch = bot.get_channel(old_channel_id) or await bot.fetch_channel(old_channel_id)
            await old_ch.get_partial_message(old_message_id).delete()
        except (discord.HTTPException, AttributeError):
            pass


@danglai_sukien.autocomplete("su_kien")
async def danglai_sukien_autocomplete(interaction: discord.Interaction, current: str):
    return _event_autocomplete_choices(current)


@bot.tree.command(name="huysukien", description="(Admin) Hủy và xóa một bảng sự kiện Bang Chiến")
@app_commands.describe(id="Nhập mã ID sự kiện (hiển thị ở dòng cuối bảng sự kiện)")
@app_commands.default_permissions(manage_guild=True)
async def huysukien(interaction: discord.Interaction, id: int):
    ev = db.execute("SELECT * FROM events WHERE id = ?", (id,)).fetchone()
    if not ev:
        await interaction.response.send_message("Không tìm thấy sự kiện với mã ID này.", ephemeral=True)
        return
    db.execute("DELETE FROM rsvp WHERE event_id = ?", (id,))
    db.execute("DELETE FROM events WHERE id = ?", (id,))
    db.commit()
    try:
        channel = bot.get_channel(ev["channel_id"]) or await bot.fetch_channel(ev["channel_id"])
        await channel.get_partial_message(ev["message_id"]).delete()
    except (discord.HTTPException, AttributeError):
        pass
    await interaction.response.send_message(
        f"Đã hủy và xóa sự kiện **#{id} ({ev['title']})**.", ephemeral=True
    )
