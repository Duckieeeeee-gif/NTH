import sqlite3

import discord

from nth.client import bot
from nth.config import fold, normalize_sect, now, to_int
from nth.db import db, get_setting, upsert_member, upsert_rsvp
from nth.services.roles import grant_member_role_and_nick, sect_options
from nth.ui.profile import ProfileLayout


class SearchNameModal(discord.ui.Modal):
    """Modal tìm kiếm nhanh tên nhân vật ngay trong giao diện."""

    def __init__(self, picker_view: "InteractiveMemberPicker", is_initial: bool = False):
        if picker_view.mode == "ntk":
            title = "Tìm tên Nhất Tuyến Khiên"
            placeholder = "VD: Quốc, Miêu... (bỏ trống để xem toàn bộ A-Z)"
        else:
            title = "Tìm tên nhân vật báo danh"
            placeholder = "VD: Quốc, Miêu, Tố Vấn... (bỏ trống để xem tất cả)"
        super().__init__(title=title)
        self.picker_view = picker_view
        self.is_initial = is_initial
        self.query_input = discord.ui.TextInput(
            label="Nhập vài chữ trong tên nhân vật",
            placeholder=placeholder,
            default=picker_view.search_query,
            required=False,
            max_length=40,
        )
        self.add_item(self.query_input)

    async def on_submit(self, interaction: discord.Interaction):
        query = self.query_input.value.strip()
        self.picker_view.search_query = query
        self.picker_view.page = 0

        if query:
            rows = self.picker_view.get_filtered_rows()
            key = fold(query)
            exact = [r for r in rows if fold(r["ign"]) == key]
            if len(exact) == 1:
                await self.picker_view.apply_selection(
                    interaction, exact[0]["ign"], send_new=self.is_initial
                )
                return

        self.picker_view.build_ui()
        if self.is_initial:
            await interaction.response.send_message(view=self.picker_view, ephemeral=True)
        else:
            await interaction.response.edit_message(view=self.picker_view)


class RequestJoinModal(discord.ui.Modal):
    """Modal cho người mới vào bang chưa có tên trong file CSV gửi yêu cầu chờ Quản lý duyệt."""

    def __init__(self, event_id: int = None, is_initial: bool = False):
        super().__init__(title="Xin vào bang (Chờ Quản lý duyệt)")
        self.event_id = event_id
        self.is_initial = is_initial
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
            self.power_input = discord.ui.TextInput(
                custom_id="req_join_power",
                placeholder="VD: 155000",
                required=True,
                max_length=10,
            )
            self.add_item(discord.ui.Label(text="Tên nhân vật chính xác trong game", component=self.ign_input))
            self.add_item(discord.ui.Label(text="Môn phái", component=self.clazz_select))
            self.add_item(discord.ui.Label(text="Lực chiến hiện tại", component=self.power_input))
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
            self.power_input = discord.ui.TextInput(
                label="Lực chiến hiện tại",
                placeholder="VD: 155000",
                required=True,
                max_length=10,
            )
            self.add_item(self.ign_input)
            self.add_item(self.clazz_input)
            self.add_item(self.power_input)

    async def on_submit(self, interaction: discord.Interaction):
        ign = " ".join(self.ign_input.value.split())
        if self.clazz_select is not None and self.clazz_select.values:
            raw_clazz = self.clazz_select.values[0]
        elif self.clazz_input is not None:
            raw_clazz = self.clazz_input.value
        else:
            raw_clazz = ""
        clazz = normalize_sect(raw_clazz)
        power = to_int(self.power_input.value, 0)

        existing = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
        if existing and not existing["discord_id"]:
            db.execute(
                "UPDATE members SET discord_id = ?, power = ?, updated_at = ? WHERE ign = ?",
                (interaction.user.id, power or existing["power"], now(), existing["ign"]),
            )
            db.commit()
            notes = await grant_member_role_and_nick(interaction.guild, interaction.user.id, existing["ign"])
            updated = db.execute("SELECT * FROM members WHERE ign = ?", (existing["ign"],)).fetchone()
            profile = ProfileLayout(updated, header_title="Đã Tìm Thấy & Vào Bang Ngay", extra_notes=notes)
            if self.is_initial:
                await interaction.response.send_message(view=profile, ephemeral=True)
            else:
                await interaction.response.edit_message(view=profile)
            return

        cur = db.execute(
            "INSERT INTO pending_requests (discord_id, ign, clazz, power, level, created_at) VALUES (?, ?, ?, ?, 69, ?)",
            (interaction.user.id, ign, clazz, power, now()),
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

        box = discord.ui.Container(accent_colour=discord.Colour(0xF39C12))
        box.add_item(
            discord.ui.TextDisplay(
                "## Đã Gửi Yêu Cầu Chờ Quản Lý Duyệt\n"
                f"Nhân vật **{ign}** (`{clazz}` · Lực chiến: `{power:,}`) chưa có trong danh sách CSV hiện tại.\n"
                "Hệ thống đã gửi thông báo cho **Ban Quản Lý** duyệt. Ngay khi được duyệt, bạn sẽ tự động được cấp Role thành viên bang."
            )
        )
        view = discord.ui.LayoutView(timeout=180)
        view.add_item(box)
        if self.is_initial:
            await interaction.response.send_message(view=view, ephemeral=True)
        else:
            await interaction.response.edit_message(view=view)


class AdminApprovalLayout(discord.ui.LayoutView):
    """Bảng để Quản lý bấm Duyệt hoặc Từ chối khi có thành viên mới chưa có tên trong CSV."""

    def __init__(self, req_id: int, guild_id: int):
        super().__init__(timeout=None)
        req = db.execute("SELECT * FROM pending_requests WHERE id = ?", (req_id,)).fetchone()
        if not req:
            return
        box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
        box.add_item(
            discord.ui.TextDisplay(
                f"## Yêu Cầu Xin Vào Bang Mới (#{req_id})\n"
                f"**Tài khoản Discord:** <@{req['discord_id']}>\n"
                f"**Tên nhân vật:** **{req['ign']}**\n"
                f"**Môn phái:** `{req['clazz']}` · **Lực chiến:** `{req['power']:,}`\n"
                f"**Gửi lúc:** `{req['created_at']}`"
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
        upsert_member(
            req["ign"], req["power"], req["clazz"], req["level"], now(),
            discord_id=req["discord_id"], update_discord_id=True,
        )
        db.commit()
        notes = await grant_member_role_and_nick(guild, req["discord_id"], req["ign"])

        box = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71))
        box.add_item(
            discord.ui.TextDisplay(
                f"## Đã Duyệt Thành Viên Vào Bang (#{req_id})\n"
                f"Nhân vật **{req['ign']}** (`{req['clazz']}`) đã được gắn cho <@{req['discord_id']}>.\n"
                f"**Người duyệt:** <@{interaction.user.id}>\n"
                + ("\n".join(notes) if notes else "")
            )
        )
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(box)
        await interaction.response.edit_message(view=view)

        try:
            u = bot.get_user(req["discord_id"]) or await bot.fetch_user(req["discord_id"])
            await u.send(
                f"Yêu cầu vào bang của nhân vật **{req['ign']}** đã được Quản lý duyệt. Bạn đã được cấp Role thành viên bang."
            )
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


class InteractiveMemberPicker(discord.ui.LayoutView):
    """
    Giao diện chọn tên nhân vật trực tiếp trên UI:
    - Bấm nút trên bảng sẽ mở thẳng ô tìm kiếm; gõ đúng tên thì xác nhận ngay,
      khớp 1 kết quả thì hiện nút xác nhận 1 chạm, nhiều kết quả thì hiện danh sách đã lọc.
    - Bỏ trống ô tìm kiếm để xem toàn bộ danh sách chia theo vần A-Z (tối đa 75 người/trang).
    """

    def __init__(
        self,
        user_id: int,
        mode: str = "baodanh",
        event_id: int = None,
        auto_rsvp_status: str = None,
        build_immediately: bool = True,
    ):
        super().__init__(timeout=300)
        self.user_id = user_id
        self.mode = mode  # "baodanh" hoặc "ntk"
        self.event_id = event_id
        self.auto_rsvp_status = auto_rsvp_status
        self.search_query = ""
        self.page = 0
        if build_immediately:
            self.build_ui()

    def get_filtered_rows(self) -> list[sqlite3.Row]:
        key = fold(self.search_query)
        rows = db.execute("SELECT * FROM members ORDER BY ign ASC").fetchall()
        out = []
        for r in rows:
            if self.mode == "ntk" and r["discord_id"] == self.user_id:
                continue
            if key and key not in fold(r["ign"]) and key not in fold(r["clazz"]):
                continue
            out.append(r)
        if key:
            def _rank(r):
                f_ign = fold(r["ign"])
                if f_ign == key:
                    tier = 0
                elif f_ign.startswith(key):
                    tier = 1
                elif f" {key}" in f" {f_ign}":
                    tier = 2
                elif key in f_ign:
                    tier = 3
                else:
                    tier = 4
                return (tier, f_ign)
            out.sort(key=_rank)
        else:
            out.sort(key=lambda r: fold(r["ign"]))
        return out

    def build_ui(self):
        self.clear_items()
        rows = self.get_filtered_rows()
        per_page = 25 if self.search_query else 75
        total_pages = max(1, -(-len(rows) // per_page))
        self.page = max(0, min(self.page, total_pages - 1))
        page_rows = rows[self.page * per_page : (self.page + 1) * per_page]

        me = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1",
            (self.user_id,),
        ).fetchone()

        if self.mode == "ntk":
            color = 0xFF6B81
            cur_ntk = f"**{me['ntk_partner']}**" if (me and me["ntk_partner"]) else "*Chưa chọn ai*"
            title = "## Chọn Thành Viên Có Nhất Tuyến Khiên Cùng Với Bạn"
            desc = (
                f"**Nhân vật của bạn:** **{me['ign'] if me else 'Chưa báo danh'}** · "
                f"**Đang nối dây với:** {cur_ntk}\n"
                "Chọn tên người có **Nhất Tuyến Khiên** với bạn ở bên dưới, hoặc bấm **Tìm lại** để lọc nhanh theo tên.\n"
                "-# Khi chia Tổ Đội Bang Chiến, hệ thống sẽ ưu tiên xếp 2 người có Nhất Tuyến Khiên vào chung 1 đội."
            )
        else:
            color = 0x5865F2
            cur_char = f"**{me['ign']}** (`{me['clazz']}`)" if me else "*Chưa báo danh*"
            title = "## Chọn Nhân Vật Của Bạn Trong Danh Sách Bang"
            desc = (
                f"**Nhân vật hiện tại:** {cur_char}\n"
                "Chọn đúng nhân vật của bạn ở bên dưới để **vào bang & nhận Role ngay**, hoặc bấm **Tìm lại** để gõ tên khác.\n"
                "-# Nếu tên bạn chưa có trong danh sách, hãy bấm nút **Tên chưa có trong list (Chờ duyệt)** ở dưới."
            )

        if self.search_query:
            desc += f"\n**Kết quả cho từ khóa:** `{self.search_query}` (**{len(rows)}** kết quả)"

        box = discord.ui.Container(accent_colour=discord.Colour(color))
        box.add_item(discord.ui.TextDisplay(f"{title}\n{desc}"))
        box.add_item(discord.ui.Separator())

        if self.search_query and len(rows) == 1:
            r = rows[0]
            if self.mode == "ntk":
                ntk_note = f" · Đang nối: `{r['ntk_partner']}`" if r["ntk_partner"] else ""
                box.add_item(
                    discord.ui.TextDisplay(
                        f"**Tìm thấy 1 nhân vật khớp:**\n"
                        f"**{r['ign']}** · `{r['clazz']}` · LC: **{r['power']:,}**{ntk_note}"
                    )
                )
                confirm_btn = discord.ui.Button(
                    label=f"Chọn Nhất Tuyến Khiên: {r['ign']}"[:80],
                    style=discord.ButtonStyle.success,
                )
            else:
                is_mine = (r["discord_id"] == self.user_id)
                owner_note = (
                    " *(Nhân vật hiện tại của bạn)*"
                    if is_mine
                    else (f" *(Đã được <@{r['discord_id']}> nhận)*" if r["discord_id"] else " *(Sẵn sàng nhận ngay)*")
                )
                box.add_item(
                    discord.ui.TextDisplay(
                        f"**Tìm thấy 1 nhân vật khớp:**\n"
                        f"**{r['ign']}** · `{r['clazz']}` · LC: **{r['power']:,}** · Lv.{r['level']}{owner_note}"
                    )
                )
                confirm_btn = discord.ui.Button(
                    label=f"Xác nhận chọn: {r['ign']}"[:80],
                    style=discord.ButtonStyle.success,
                )

            target_ign = r["ign"]

            async def _quick_confirm(interaction: discord.Interaction):
                await self.apply_selection(interaction, target_ign, send_new=False)

            confirm_btn.callback = _quick_confirm
            quick_row = discord.ui.ActionRow()
            quick_row.add_item(confirm_btn)
            box.add_item(quick_row)
        elif page_rows:
            sub_chunks = [page_rows[i : i + 25] for i in range(0, len(page_rows), 25)]
            for idx, chunk in enumerate(sub_chunks, start=1):
                first_name = chunk[0]["ign"]
                last_name = chunk[-1]["ign"]
                options = []
                for r in chunk:
                    if self.mode == "ntk":
                        is_current = bool(me and me["ntk_partner"] and me["ntk_partner"].lower() == r["ign"].lower())
                        ntk_tag = f" [Đang nối: {r['ntk_partner']}]" if r["ntk_partner"] else ""
                        options.append(
                            discord.SelectOption(
                                label=f"{r['ign']} · {r['clazz']}"[:100],
                                description=f"Lực chiến: {r['power']:,}{ntk_tag}"[:100],
                                value=r["ign"][:100],
                                default=is_current,
                            )
                        )
                    else:
                        is_mine = (r["discord_id"] == self.user_id)
                        tag = " (Của bạn)" if is_mine else (" (Đã có chủ)" if r["discord_id"] else "")
                        options.append(
                            discord.SelectOption(
                                label=f"{r['ign']} · {r['clazz']}{tag}"[:100],
                                description=f"Lực chiến: {r['power']:,} · Lv.{r['level']}"[:100],
                                value=r["ign"][:100],
                                default=is_mine,
                            )
                        )

                if not self.search_query:
                    placeholder = f"Danh sách {idx}: [{first_name[:18]}] -> [{last_name[:18]}] ({len(chunk)} người)"
                else:
                    page_note = f" · Trang {self.page + 1}/{total_pages}" if total_pages > 1 else ""
                    placeholder = f"Chọn đúng tên nhân vật ({len(rows)} kết quả{page_note})"
                select_menu = discord.ui.Select(placeholder=placeholder[:100], options=options)
                select_menu.callback = self.on_select_member
                sel_row = discord.ui.ActionRow()
                sel_row.add_item(select_menu)
                box.add_item(sel_row)
        elif self.search_query:
            box.add_item(
                discord.ui.TextDisplay(
                    "*Không tìm thấy nhân vật nào khớp. Hãy bấm **Tìm lại** để gõ ít chữ hơn hoặc bỏ dấu"
                    + ("" if self.mode == "ntk" else ", hoặc bấm **Tên chưa có trong list** nếu bạn mới vào bang")
                    + ".*"
                )
            )
        else:
            box.add_item(discord.ui.TextDisplay("*Danh sách bang hiện chưa có nhân vật nào.*"))

        ctrl_row = discord.ui.ActionRow()
        sec = discord.ButtonStyle.secondary

        btn_search = discord.ui.Button(
            label="Tìm lại" if self.search_query else "Tìm tên nhanh",
            style=discord.ButtonStyle.primary,
        )
        btn_search.callback = self.open_search
        ctrl_row.add_item(btn_search)

        if total_pages > 1:
            btn_prev = discord.ui.Button(label="<", style=sec, disabled=(self.page == 0))
            btn_next = discord.ui.Button(label=">", style=sec, disabled=(self.page >= total_pages - 1))
            btn_prev.callback = self.go_prev
            btn_next.callback = self.go_next
            ctrl_row.add_item(btn_prev)
            ctrl_row.add_item(btn_next)

        if self.mode == "baodanh":
            btn_request = discord.ui.Button(label="Tên chưa có trong list (Chờ duyệt)", style=sec)
            btn_request.callback = self.open_request_modal
            ctrl_row.add_item(btn_request)

            if me and len(ctrl_row.children) < 5:
                btn_unclaim = discord.ui.Button(label="Hủy báo danh", style=discord.ButtonStyle.danger)
                btn_unclaim.callback = self.on_unclaim
                ctrl_row.add_item(btn_unclaim)
        else:
            if me and me["ntk_partner"]:
                btn_clear_ntk = discord.ui.Button(
                    label=f"Gỡ Nhất Tuyến Khiên ({me['ntk_partner'][:14]})",
                    style=discord.ButtonStyle.danger,
                )
                btn_clear_ntk.callback = self.on_clear_ntk
                ctrl_row.add_item(btn_clear_ntk)

        box.add_item(ctrl_row)
        self.add_item(box)

    async def go_prev(self, interaction: discord.Interaction):
        self.page -= 1
        self.build_ui()
        await interaction.response.edit_message(view=self)

    async def go_next(self, interaction: discord.Interaction):
        self.page += 1
        self.build_ui()
        await interaction.response.edit_message(view=self)

    async def open_search(self, interaction: discord.Interaction):
        await interaction.response.send_modal(SearchNameModal(self, is_initial=False))

    async def open_request_modal(self, interaction: discord.Interaction):
        await interaction.response.send_modal(RequestJoinModal(event_id=self.event_id))

    async def on_unclaim(self, interaction: discord.Interaction):
        from nth.client import simple_layout
        from nth.features.events import refresh_message

        old_rows = db.execute("SELECT ign FROM members WHERE discord_id = ?", (self.user_id,)).fetchall()
        old_names = ", ".join(f"**{r['ign']}**" for r in old_rows)
        db.execute("UPDATE members SET discord_id = NULL WHERE discord_id = ?", (self.user_id,))
        db.commit()

        await interaction.response.defer(thinking=False)
        if self.event_id:
            ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
            if ev:
                await refresh_message(ev)

        self.stop()
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            msg = f"Đã hủy báo danh nhân vật {old_names}." if old_names else "Đã hủy báo danh."
            await interaction.edit_original_response(view=simple_layout(msg, 0x95A5A6, timeout=30))

    async def on_clear_ntk(self, interaction: discord.Interaction):
        from nth.features.events import refresh_message

        me = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1",
            (self.user_id,),
        ).fetchone()
        if me:
            old_partner = me["ntk_partner"]
            db.execute("UPDATE members SET ntk_partner = NULL WHERE ign = ?", (me["ign"],))
            if old_partner:
                db.execute(
                    "UPDATE members SET ntk_partner = NULL WHERE ign = ? AND ntk_partner = ?",
                    (old_partner, me["ign"]),
                )
            db.commit()

        if self.event_id:
            ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
            if ev:
                await refresh_message(ev)

        self.build_ui()
        await interaction.response.edit_message(view=self)

    async def on_select_member(self, interaction: discord.Interaction):
        selected_ign = interaction.data["values"][0]
        await self.apply_selection(interaction, selected_ign, send_new=False)

    async def apply_selection(self, interaction: discord.Interaction, selected_ign: str, send_new: bool = False):
        from nth.features.events import refresh_message

        target = db.execute("SELECT * FROM members WHERE ign = ?", (selected_ign,)).fetchone()
        if not target:
            await interaction.response.send_message("Nhân vật không còn tồn tại.", ephemeral=True)
            return

        if self.mode == "ntk":
            me = db.execute(
                "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1",
                (self.user_id,),
            ).fetchone()
            if not me:
                await interaction.response.send_message(
                    "Bạn cần chọn nhân vật của mình trước khi gắn Nhất Tuyến Khiên.", ephemeral=True
                )
                return

            if send_new:
                await interaction.response.defer(ephemeral=True, thinking=True)
            else:
                await interaction.response.defer(thinking=False)

            if me["ntk_partner"]:
                db.execute(
                    "UPDATE members SET ntk_partner = NULL WHERE ign = ? AND ntk_partner = ?",
                    (me["ntk_partner"], me["ign"]),
                )

            db.execute("UPDATE members SET ntk_partner = ? WHERE ign = ?", (target["ign"], me["ign"]))
            db.execute("UPDATE members SET ntk_partner = ? WHERE ign = ?", (me["ign"], target["ign"]))
            db.commit()

            if self.event_id:
                ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
                if ev:
                    await refresh_message(ev)

            updated_me = db.execute("SELECT * FROM members WHERE ign = ?", (me["ign"],)).fetchone()
            extra = [
                f"Đã tích dấu **Nhất Tuyến Khiên** giữa **{me['ign']}** và **{target['ign']}**.",
                "-# Khi chia đội Bang Chiến, hệ thống sẽ ưu tiên xếp 2 bạn vào chung 1 Tổ Đội.",
            ]
            result_view = ProfileLayout(updated_me, header_title="Đã Chọn Nhất Tuyến Khiên", extra_notes=extra)
            if send_new:
                await interaction.followup.send(view=result_view, ephemeral=True)
            else:
                await interaction.edit_original_response(view=result_view)
            return

        if target["discord_id"] and target["discord_id"] != self.user_id and not interaction.permissions.manage_guild:
            await interaction.response.send_message(
                f"Nhân vật **{target['ign']}** đã được <@{target['discord_id']}> chọn trước đó.",
                ephemeral=True,
            )
            return

        if send_new:
            await interaction.response.defer(ephemeral=True, thinking=True)
        else:
            await interaction.response.defer(thinking=False)

        db.execute("UPDATE members SET discord_id = NULL WHERE discord_id = ? AND ign != ?", (self.user_id, target["ign"]))
        db.execute(
            "UPDATE members SET discord_id = ?, updated_at = ? WHERE ign = ?",
            (self.user_id, now(), target["ign"]),
        )
        db.commit()

        notes = await grant_member_role_and_nick(interaction.guild, self.user_id, target["ign"])

        if self.event_id and self.auto_rsvp_status:
            ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
            if ev and not ev["closed"]:
                yes_count = db.execute(
                    "SELECT COUNT(*) FROM rsvp WHERE event_id = ? AND status = 'yes'", (self.event_id,)
                ).fetchone()[0]
                status_to_set = self.auto_rsvp_status
                mode_to_set = ""
                if status_to_set in ("pvp", "pve"):
                    mode_to_set, status_to_set = status_to_set, "yes"
                if status_to_set == "yes" and yes_count >= ev["capacity"]:
                    status_to_set = "late"
                upsert_rsvp(self.event_id, self.user_id, status_to_set, mode=mode_to_set)
                db.commit()
                notes.append(f"Đã tự động tích dấu **{status_to_set.upper()}** cho sự kiện **{ev['title']}**.")
                await refresh_message(ev)
        elif self.event_id:
            ev = db.execute("SELECT * FROM events WHERE id = ?", (self.event_id,)).fetchone()
            if ev:
                await refresh_message(ev)

        updated_row = db.execute("SELECT * FROM members WHERE ign = ?", (target["ign"],)).fetchone()
        result_view = ProfileLayout(updated_row, header_title="Báo Danh & Nhận Role Thành Công", extra_notes=notes)
        if send_new:
            await interaction.followup.send(view=result_view, ephemeral=True)
        else:
            await interaction.edit_original_response(view=result_view)
