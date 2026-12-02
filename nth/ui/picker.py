import discord

from nth.client import bot, make_close_button, simple_layout
from nth.config import now
from nth.db import db, get_setting, upsert_member, upsert_rsvp
from nth.sects import normalize_sect, sect_badge
from nth.services.roles import grant_member_role_and_nick, sect_options
from nth.ui.profile import ProfileLayout

RSVP_ACTION_LABELS = {
    "yes": "Tham gia",
    "late": "Đi trễ / Dự bị",
    "no": "Báo vắng",
    "pvp": "Tham gia (PVP)",
    "pve": "Tham gia (PVE - Đẩy trụ)",
}


def _apply_auto_rsvp(event_id: int, discord_id: int, status_key: str) -> str:
    """Tự động ghi nhận điểm danh cho sự kiện sau khi Admin duyệt. Trả về dòng ghi chú (hoặc '')."""
    if not event_id or not status_key:
        return ""
    ev = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if not ev or ev["closed"]:
        return ""
    status_to_set = status_key
    mode_to_set = ""
    if status_to_set in ("pvp", "pve"):
        mode_to_set, status_to_set = status_to_set, "yes"
    if status_to_set == "yes":
        yes_count = db.execute(
            "SELECT COUNT(*) FROM rsvp WHERE event_id = ? AND status = 'yes'", (event_id,)
        ).fetchone()[0]
        if yes_count >= ev["capacity"]:
            status_to_set = "late"
    upsert_rsvp(event_id, discord_id, status_to_set, mode=mode_to_set)
    db.commit()
    label = RSVP_ACTION_LABELS.get(status_key, status_to_set.upper())
    if status_to_set == "late" and status_key in ("yes", "pvp", "pve"):
        label = "Đi trễ / Dự bị (đội chính đã đủ)"
    return f"Đã tự động ghi nhận **{label}** cho sự kiện **{ev['title']}**."


class RequestJoinModal(discord.ui.Modal):
    """Modal cho thành viên lần đầu nhập tên nhân vật và môn phái để Quản lý duyệt."""

    def __init__(self, event_id: int = None, auto_rsvp_status: str = None):
        super().__init__(title="Xin vào bang (Chờ Quản lý duyệt)")
        self.event_id = event_id
        self.auto_rsvp_status = auto_rsvp_status or ""
        self.clazz_select = None
        self.clazz_input = None

        if hasattr(discord.ui, "Label"):
            self.ign_input = discord.ui.TextInput(
                custom_id="req_join_ign",
                placeholder="Nhập đúng tên nhân vật của bạn...",
                min_length=2,
                max_length=32,
                required=True,
            )
            self.clazz_select = discord.ui.Select(
                custom_id="req_join_sect",
                placeholder="Chọn môn phái của bạn...",
                options=sect_options(),
                min_values=1,
                max_values=1,
            )
            self.add_item(discord.ui.Label(text="Tên nhân vật chính xác trong game", component=self.ign_input))
            self.add_item(discord.ui.Label(text="Môn phái", component=self.clazz_select))
        else:
            self.ign_input = discord.ui.TextInput(
                label="Tên nhân vật chính xác trong game",
                placeholder="Nhập đúng tên nhân vật của bạn...",
                min_length=2,
                max_length=32,
                required=True,
            )
            self.clazz_input = discord.ui.TextInput(
                label="Môn phái",
                placeholder="VD: Tố Vấn, Thiết Y, Huyết Hà, Thần Tương, Cửu Linh...",
                min_length=2,
                max_length=20,
                required=True,
            )
            self.add_item(self.ign_input)
            self.add_item(self.clazz_input)

    async def on_submit(self, interaction: discord.Interaction):
        ign = " ".join(self.ign_input.value.split())
        if self.clazz_select is not None and self.clazz_select.values:
            raw_clazz = self.clazz_select.values[0]
        elif self.clazz_input is not None:
            raw_clazz = self.clazz_input.value
        else:
            raw_clazz = ""
        clazz = normalize_sect(raw_clazz)

        cur = db.execute(
            """
            INSERT INTO pending_requests (discord_id, ign, clazz, power, level, created_at, event_id, auto_rsvp_status)
            VALUES (?, ?, ?, 0, 1, ?, ?, ?)
            """,
            (interaction.user.id, ign, clazz, now(), self.event_id, self.auto_rsvp_status),
        )
        db.commit()
        req_id = cur.lastrowid

        approval_view = AdminApprovalLayout(req_id, interaction.guild.id if interaction.guild else 0)
        sent_to_admin = False

        approve_chan_id = get_setting("approve_channel_id", "") or get_setting("announce_channel_id", "")
        if approve_chan_id:
            try:
                ch = bot.get_channel(int(approve_chan_id)) or await bot.fetch_channel(int(approve_chan_id))
                await ch.send(view=approval_view)
                sent_to_admin = True
            except discord.HTTPException:
                pass

        admin_id = get_setting("admin_id", "")
        if admin_id and not sent_to_admin:
            try:
                adm = bot.get_user(int(admin_id)) or await bot.fetch_user(int(admin_id))
                await adm.send(view=approval_view)
            except discord.HTTPException:
                pass

        rsvp_note = ""
        if self.auto_rsvp_status in RSVP_ACTION_LABELS:
            rsvp_note = f"\nSau khi được duyệt, bot sẽ tự động ghi nhận **{RSVP_ACTION_LABELS[self.auto_rsvp_status]}** cho bạn."

        view = discord.ui.LayoutView(timeout=180)
        box = discord.ui.Container(accent_colour=discord.Colour(0xF39C12))
        box.add_item(
            discord.ui.TextDisplay(
                "## Đã Gửi Yêu Cầu Chờ Quản Lý Duyệt\n"
                f"Nhân vật **{ign}** ({sect_badge(clazz)} {clazz}) đã được gửi tới **Ban Quản Lý**.\n"
                "Ngay khi được duyệt, tài khoản Discord của bạn sẽ được liên kết tự động, đổi biệt danh và cấp Role — "
                "từ những lần sau bạn chỉ cần bấm trực tiếp không cần nhập lại."
                + rsvp_note
            )
        )
        close_row = discord.ui.ActionRow()
        close_row.add_item(make_close_button(view))
        box.add_item(close_row)
        view.add_item(box)
        await interaction.response.send_message(view=view, ephemeral=True)


class AdminApprovalLayout(discord.ui.LayoutView):
    """Bảng để Quản lý bấm Duyệt hoặc Từ chối khi thành viên mới gửi thông tin."""

    def __init__(self, req_id: int, guild_id: int):
        super().__init__(timeout=None)
        req = db.execute("SELECT * FROM pending_requests WHERE id = ?", (req_id,)).fetchone()
        if not req:
            return
        extra_lines = []
        rsvp_key = req["auto_rsvp_status"] if "auto_rsvp_status" in req.keys() else ""
        if rsvp_key in RSVP_ACTION_LABELS:
            extra_lines.append(f"**Điểm danh kèm theo:** {RSVP_ACTION_LABELS[rsvp_key]}")
        existing = db.execute("SELECT discord_id FROM members WHERE ign = ?", (req["ign"],)).fetchone()
        if existing and existing["discord_id"] and existing["discord_id"] != req["discord_id"]:
            extra_lines.append(f"-# Lưu ý: tên này đang liên kết với <@{existing['discord_id']}>.")
        extra_block = ("\n" + "\n".join(extra_lines)) if extra_lines else ""

        box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
        box.add_item(
            discord.ui.TextDisplay(
                f"## Yêu Cầu Duyệt Thành Viên (#{req_id})\n"
                f"**Tài khoản Discord:** <@{req['discord_id']}>\n"
                f"**Tên nhân vật:** **{req['ign']}**\n"
                f"**Môn phái:** {sect_badge(req['clazz'])} {req['clazz']}\n"
                f"**Gửi lúc:** `{req['created_at']}`"
                + extra_block
            )
        )
        box.add_item(discord.ui.Separator())

        row = discord.ui.ActionRow()
        btn_ok = discord.ui.Button(
            label="Duyệt vào bang & Cấp Role",
            style=discord.ButtonStyle.success,
            custom_id=f"req_ok:{req_id}:{guild_id}",
        )
        btn_no = discord.ui.Button(
            label="Từ chối",
            style=discord.ButtonStyle.danger,
            custom_id=f"req_no:{req_id}:{guild_id}",
        )

        async def on_ok(inter: discord.Interaction):
            await handle_approval_action(inter, req_id, guild_id, approve=True)

        async def on_no(inter: discord.Interaction):
            await handle_approval_action(inter, req_id, guild_id, approve=False)

        btn_ok.callback = on_ok
        btn_no.callback = on_no
        row.add_item(btn_ok)
        row.add_item(btn_no)
        box.add_item(row)
        self.add_item(box)


async def handle_approval_action(interaction: discord.Interaction, req_id: int, guild_id: int, approve: bool):
    from nth.features.events import refresh_message

    if interaction.guild and not interaction.permissions.manage_guild:
        await interaction.response.send_message("Chỉ Quản lý bang mới có quyền duyệt.", ephemeral=True)
        return

    req = db.execute("SELECT * FROM pending_requests WHERE id = ?", (req_id,)).fetchone()
    if not req:
        await interaction.response.send_message("Yêu cầu này đã được xử lý trước đó.", ephemeral=True)
        return

    db.execute("DELETE FROM pending_requests WHERE id = ?", (req_id,))
    db.commit()

    guild = interaction.guild or (bot.get_guild(guild_id) if guild_id else None)

    if approve:
        db.execute("UPDATE members SET discord_id = NULL WHERE discord_id = ? AND ign != ?", (req["discord_id"], req["ign"]))
        upsert_member(
            req["ign"], 0, req["clazz"], 1, now(),
            discord_id=req["discord_id"], update_discord_id=True,
        )
        db.commit()
        notes = await grant_member_role_and_nick(guild, req["discord_id"], req["ign"])

        ev_id = req["event_id"] if "event_id" in req.keys() else None
        rsvp_status = req["auto_rsvp_status"] if "auto_rsvp_status" in req.keys() else ""
        rsvp_note = _apply_auto_rsvp(ev_id, req["discord_id"], rsvp_status)
        if rsvp_note:
            notes.append(rsvp_note)
            ev = db.execute("SELECT * FROM events WHERE id = ?", (ev_id,)).fetchone()
            if ev:
                await refresh_message(ev)

        box = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71))
        box.add_item(
            discord.ui.TextDisplay(
                f"## Đã Duyệt Thành Viên Vào Bang (#{req_id})\n"
                f"Nhân vật **{req['ign']}** ({sect_badge(req['clazz'])} {req['clazz']}) đã được liên kết với <@{req['discord_id']}>.\n"
                f"**Người duyệt:** <@{interaction.user.id}>\n"
                + ("\n".join(notes) if notes else "")
            )
        )
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(box)
        await interaction.response.edit_message(view=view)

        try:
            u = bot.get_user(req["discord_id"]) or await bot.fetch_user(req["discord_id"])
            dm_text = (
                f"Yêu cầu vào bang của nhân vật **{req['ign']}** đã được Quản lý duyệt. "
                "Tài khoản của bạn đã được liên kết và cấp Role thành viên bang."
            )
            if rsvp_note:
                dm_text += f"\n{rsvp_note}"
            await u.send(dm_text)
        except discord.HTTPException:
            pass
    else:
        box = discord.ui.Container(accent_colour=discord.Colour(0xE74C3C))
        box.add_item(
            discord.ui.TextDisplay(
                f"## Đã Từ Chối Yêu Cầu (#{req_id})\n"
                f"Đã từ chối yêu cầu nhân vật **{req['ign']}** của <@{req['discord_id']}>.\n"
                f"**Người xử lý:** <@{interaction.user.id}>"
            )
        )
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(box)
        await interaction.response.edit_message(view=view)


async def _apply_ntk_selection(
    interaction: discord.Interaction,
    me,
    selected_users: list,
    event_id: int = None,
    edit_message: bool = False,
):
    """Lưu hoặc gỡ Nhất Tuyến Khiên từ UserSelect."""
    from nth.features.events import refresh_message

    if not selected_users:
        old_partner = me["ntk_partner"]
        db.execute("UPDATE members SET ntk_partner = NULL WHERE ign = ?", (me["ign"],))
        if old_partner:
            db.execute(
                "UPDATE members SET ntk_partner = NULL WHERE ign = ? AND ntk_partner = ?",
                (old_partner, me["ign"]),
            )
        db.commit()
        if event_id:
            ev = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            if ev:
                await refresh_message(ev)
        view = simple_layout("Đã gỡ liên kết **Nhất Tuyến Khiên** của bạn.", 0x95A5A6, closable=True)
        if edit_message:
            await interaction.response.edit_message(view=view)
        else:
            await interaction.response.send_message(view=view, ephemeral=True)
        return

    target_user = selected_users[0]
    if target_user.id == interaction.user.id:
        await interaction.response.send_message(
            "Bạn không thể chọn chính mình làm Nhất Tuyến Khiên.", ephemeral=True
        )
        return
    if getattr(target_user, "bot", False):
        await interaction.response.send_message(
            "Không thể chọn Bot làm Nhất Tuyến Khiên.", ephemeral=True
        )
        return

    target = db.execute(
        "SELECT * FROM members WHERE discord_id = ? ORDER BY ign ASC LIMIT 1",
        (target_user.id,),
    ).fetchone()
    target_ign = target["ign"] if target else target_user.display_name

    if me["ntk_partner"]:
        db.execute(
            "UPDATE members SET ntk_partner = NULL WHERE ign = ? AND ntk_partner = ?",
            (me["ntk_partner"], me["ign"]),
        )
    if target and target["ntk_partner"]:
        db.execute(
            "UPDATE members SET ntk_partner = NULL WHERE ign = ? AND ntk_partner = ?",
            (target["ntk_partner"], target["ign"]),
        )

    db.execute("UPDATE members SET ntk_partner = ? WHERE ign = ?", (target_ign, me["ign"]))
    if target:
        db.execute("UPDATE members SET ntk_partner = ? WHERE ign = ?", (me["ign"], target["ign"]))
    db.commit()

    if event_id:
        ev = db.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
        if ev:
            await refresh_message(ev)

    updated_me = db.execute("SELECT * FROM members WHERE ign = ?", (me["ign"],)).fetchone()
    extra = [
        f"Đã nối **Nhất Tuyến Khiên** giữa **{me['ign']}** và **{target_ign}** (<@{target_user.id}>).",
        "-# Khi chia đội Bang Chiến, hệ thống sẽ ưu tiên xếp 2 bạn vào chung 1 Tổ Đội.",
    ]
    result_view = ProfileLayout(updated_me, header_title="Đã Chọn Nhất Tuyến Khiên", extra_notes=extra)
    if edit_message:
        await interaction.response.edit_message(view=result_view)
    else:
        await interaction.response.send_message(view=result_view, ephemeral=True)


class NtkSelectModal(discord.ui.Modal):
    """Modal chọn Nhất Tuyến Khiên trực tiếp bằng UserSelect (tìm theo biệt danh/ingame trong server)."""

    def __init__(self, user_id: int, me, event_id: int = None):
        super().__init__(title="Chọn Nhất Tuyến Khiên")
        self.user_id = user_id
        self.event_id = event_id

        default_values = []
        if me and me["ntk_partner"]:
            partner = db.execute(
                "SELECT discord_id FROM members WHERE ign = ? AND discord_id IS NOT NULL",
                (me["ntk_partner"],),
            ).fetchone()
            if partner and partner["discord_id"]:
                default_values = [discord.Object(id=int(partner["discord_id"]))]

        self.user_select = discord.ui.UserSelect(
            custom_id="ntk_partner_select",
            placeholder="Gõ tên để tìm thành viên trong server...",
            min_values=0,
            max_values=1,
            required=False,
            default_values=default_values,
        )
        desc = (
            f"Đang nối với: {me['ntk_partner']} · Bỏ chọn rồi bấm Gửi để gỡ"
            if (me and me["ntk_partner"])
            else "Chọn thành viên trong server (ưu tiên xếp chung Tổ Đội Bang Chiến)"
        )
        self.add_item(
            discord.ui.Label(
                text="Người có Nhất Tuyến Khiên với bạn",
                description=desc[:100],
                component=self.user_select,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        me = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY ign ASC LIMIT 1",
            (self.user_id,),
        ).fetchone()
        if not me:
            await interaction.response.send_message(
                "Tài khoản của bạn chưa được duyệt trong danh sách bang.", ephemeral=True
            )
            return
        await _apply_ntk_selection(interaction, me, list(self.user_select.values), event_id=self.event_id)


class NtkPickerFallbackView(discord.ui.LayoutView):
    """Dự phòng khi phiên bản discord.py cũ chưa hỗ trợ UserSelect trong Modal."""

    def __init__(self, user_id: int, me, event_id: int = None):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.event_id = event_id

        cur_ntk = f"**{me['ntk_partner']}**" if (me and me["ntk_partner"]) else "*Chưa chọn ai*"
        box = discord.ui.Container(accent_colour=discord.Colour(0xFF6B81))
        box.add_item(
            discord.ui.TextDisplay(
                f"## Chọn Nhất Tuyến Khiên\n"
                f"**Nhân vật của bạn:** **{me['ign']}** · **Đang nối dây với:** {cur_ntk}\n"
                "Chọn thành viên trong server bên dưới để nối Nhất Tuyến Khiên."
            )
        )
        sel = discord.ui.UserSelect(
            placeholder="Gõ tên để tìm thành viên trong server...",
            min_values=0,
            max_values=1,
        )

        async def on_pick(interaction: discord.Interaction):
            fresh_me = db.execute(
                "SELECT * FROM members WHERE discord_id = ? ORDER BY ign ASC LIMIT 1",
                (self.user_id,),
            ).fetchone()
            if not fresh_me:
                await interaction.response.send_message(
                    "Tài khoản của bạn chưa được duyệt trong danh sách bang.", ephemeral=True
                )
                return
            await _apply_ntk_selection(
                interaction, fresh_me, list(sel.values), event_id=self.event_id, edit_message=True
            )

        sel.callback = on_pick
        sel_row = discord.ui.ActionRow()
        sel_row.add_item(sel)
        box.add_item(sel_row)

        ctrl_row = discord.ui.ActionRow()
        if me and me["ntk_partner"]:
            btn_clear = discord.ui.Button(label="Gỡ NTK", style=discord.ButtonStyle.secondary)

            async def on_clear(interaction: discord.Interaction):
                fresh_me = db.execute(
                    "SELECT * FROM members WHERE discord_id = ? ORDER BY ign ASC LIMIT 1",
                    (self.user_id,),
                ).fetchone()
                if fresh_me:
                    await _apply_ntk_selection(
                        interaction, fresh_me, [], event_id=self.event_id, edit_message=True
                    )

            btn_clear.callback = on_clear
            ctrl_row.add_item(btn_clear)
        ctrl_row.add_item(make_close_button(self))
        box.add_item(ctrl_row)
        self.add_item(box)
