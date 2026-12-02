import discord

from nth.client import is_guild_admin, resolve_guild, simple_layout
from nth.config import fold
from nth.db import get_setting, set_setting
from nth.services.csv_import import effective_pending, set_pending_demotions


class DemoteLayout(discord.ui.LayoutView):
    """Xem danh sách người rời bang, chọn người giữ lại, rồi xác nhận hạ quyền."""

    def __init__(self, keep=None):
        super().__init__(timeout=900)
        self.keep = set(keep or [])
        self.keep_select = None
        self.role_select = None
        self.build()

    def build(self):
        self.clear_items()
        all_pend = effective_pending()
        pend = all_pend[:25]
        stranger_id = get_setting("stranger_role_id", "")
        member_id = get_setting("member_role_id", "")

        box = discord.ui.Container(accent_colour=discord.Colour(0xE74C3C))
        box.add_item(discord.ui.TextDisplay("## Hạ Quyền Người Đã Rời Bang"))

        if not pend:
            box.add_item(discord.ui.TextDisplay("Không còn ai cần xử lý."))
            self.add_item(box)
            return

        lines = []
        for p in pend:
            tag = " — **giữ lại**" if p["discord_id"] in self.keep else ""
            lines.append(f"• <@{p['discord_id']}> · {p['ign']}{tag}")
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
        if len(all_pend) > 25:
            box.add_item(
                discord.ui.TextDisplay(f"-# Đang hiện 25/{len(all_pend)} người, xử lý xong sẽ hiện tiếp.")
            )
        box.add_item(discord.ui.Separator())

        role_line = (
            f"**Sẽ cấp role:** <@&{stranger_id}>"
            if stranger_id
            else "**Chưa chọn role Kẻ lạ mặt**, hãy chọn ở ô bên dưới."
        )
        member_line = (
            f"**Sẽ gỡ role:** <@&{member_id}>"
            if member_id
            else "Chưa cài role thành viên bang nên bot chỉ cấp role Kẻ lạ mặt."
        )
        box.add_item(
            discord.ui.TextDisplay(
                f"{role_line}\n{member_line}\n"
                "-# Người đã rời bang theo list mới nhưng chỉ ĐỔI TÊN nhân vật thì hãy chọn **giữ lại** "
                "rồi dùng `/gan_nhanvat` để gán tên mới cho họ."
            )
        )

        self.keep_select = discord.ui.Select(
            placeholder="Chọn người KHÔNG hạ quyền (nếu có)",
            min_values=0,
            max_values=len(pend),
            options=[
                discord.SelectOption(
                    label=p["ign"][:100],
                    value=str(p["discord_id"]),
                    default=(p["discord_id"] in self.keep),
                )
                for p in pend
            ],
        )
        self.keep_select.callback = self.on_keep
        row1 = discord.ui.ActionRow()
        row1.add_item(self.keep_select)
        box.add_item(row1)

        self.role_select = discord.ui.RoleSelect(
            placeholder="Chọn role Kẻ lạ mặt (chọn 1 lần là bot nhớ)", min_values=1, max_values=1
        )
        self.role_select.callback = self.on_role
        row2 = discord.ui.ActionRow()
        row2.add_item(self.role_select)
        box.add_item(row2)

        n = len([p for p in pend if p["discord_id"] not in self.keep])
        btn_ok = discord.ui.Button(
            label=f"Xác nhận hạ quyền {n} người",
            style=discord.ButtonStyle.danger,
            disabled=(not stranger_id or n == 0),
        )
        btn_ok.callback = self.on_confirm
        btn_later = discord.ui.Button(label="Để sau", style=discord.ButtonStyle.secondary)
        btn_later.callback = self.on_later
        row3 = discord.ui.ActionRow()
        row3.add_item(btn_ok)
        row3.add_item(btn_later)
        box.add_item(row3)

        self.add_item(box)

    async def on_keep(self, interaction: discord.Interaction):
        self.keep = {int(v) for v in self.keep_select.values}
        self.build()
        await interaction.response.edit_message(view=self)

    async def on_role(self, interaction: discord.Interaction):
        role = self.role_select.values[0]
        set_setting("stranger_role_id", str(role.id))
        self.build()
        await interaction.response.edit_message(view=self)

    async def on_later(self, interaction: discord.Interaction):
        await interaction.response.edit_message(
            view=simple_layout("Đã để sau. Khi cần, gõ `/xu_ly_roi_bang` để xử lý tiếp.")
        )

    async def on_confirm(self, interaction: discord.Interaction):
        guild = resolve_guild(interaction)
        if not guild:
            await interaction.response.send_message("Không xác định được server.", ephemeral=True)
            return
        if not await is_guild_admin(guild, interaction.user.id):
            await interaction.response.send_message("Chỉ Quản trị viên mới được hạ quyền.", ephemeral=True)
            return
        stranger_id = get_setting("stranger_role_id", "")
        stranger = guild.get_role(int(stranger_id)) if stranger_id else None
        if not stranger:
            await interaction.response.send_message(
                "Role Kẻ lạ mặt chưa được chọn hoặc không còn tồn tại.", ephemeral=True
            )
            return

        await interaction.response.defer()
        member_id = get_setting("member_role_id", "")
        member_role = guild.get_role(int(member_id)) if member_id else None

        done, kept, gone, failed, remaining = [], [], [], [], []
        for p in effective_pending():
            did = p["discord_id"]
            if did in self.keep:
                kept.append(p)
                continue
            try:
                m = await guild.fetch_member(did)
            except discord.NotFound:
                gone.append(p)
                continue
            except discord.HTTPException:
                failed.append(p)
                remaining.append(p)
                continue
            try:
                if member_role and member_role in m.roles:
                    await m.remove_roles(member_role, reason="Đã rời bang (theo danh sách mới)")
                if stranger not in m.roles:
                    await m.add_roles(stranger, reason="Đã rời bang (theo danh sách mới)")
                if m.nick and fold(m.nick) == fold(p["ign"]):
                    await m.edit(nick=None, reason="Đã rời bang, trả lại biệt danh")
                done.append(p)
            except discord.HTTPException:
                failed.append(p)
                remaining.append(p)

        set_pending_demotions(remaining)

        parts = [f"## Đã Hạ Quyền {len(done)} Người"]
        if done:
            parts.append(", ".join(f"<@{p['discord_id']}>" for p in done[:30]))
        if kept:
            parts.append(f"**Giữ lại:** {', '.join(p['ign'] for p in kept[:20])}")
        if gone:
            parts.append(f"**Đã tự rời server:** {len(gone)} người")
        if failed:
            parts.append(
                f"**Lỗi {len(failed)} người:** hãy kéo role của Bot lên cao hơn các role này "
                "và cấp quyền *Manage Roles*, rồi gõ `/xu_ly_roi_bang` để thử lại."
            )
        await interaction.edit_original_response(view=simple_layout("\n".join(parts), 0x2ECC71))
