import discord

from nth.db import db, get_setting
from nth.ui.picker import RequestJoinModal
from nth.ui.profile import ProfileLayout


class WelcomeGuildLayout(discord.ui.LayoutView):
    """
    Bảng chào mừng thành viên mới:
    - Khung 1: Nút 'Thành viên bang ...' (mở thẳng form nhập tên & môn phái gửi Quản lý duyệt).
    - Khung 2: Nút 'Bạn bè tới chơi' (hoặc thả reaction 🥷 bên dưới) để nhận Role Khách.
    """

    def __init__(self, bang_name: str = None):
        super().__init__(timeout=None)
        if not bang_name:
            bang_name = get_setting("guild_bang_name", "Huyết Long Pan")

        box1 = discord.ui.Container(accent_colour=discord.Colour(0x5865F2))
        box1.add_item(
            discord.ui.TextDisplay(
                f"## Chào mừng đến {bang_name}\n"
                "Bấm nút bên dưới để nhập thông tin nhân vật và gửi Quản lý duyệt."
            )
        )
        btn_member = discord.ui.Button(
            label=f"Thành viên bang {bang_name}"[:80],
            style=discord.ButtonStyle.primary,
            custom_id="welcome:member_pick",
        )
        btn_member.callback = self.on_member_click
        row1 = discord.ui.ActionRow()
        row1.add_item(btn_member)
        box1.add_item(row1)
        box1.add_item(
            discord.ui.TextDisplay(
                "-# Sau khi Quản lý duyệt, tài khoản sẽ tự động liên kết nhân vật, đổi biệt danh và cấp Role bang."
            )
        )
        self.add_item(box1)

        box2 = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71))
        box2.add_item(
            discord.ui.TextDisplay(
                f"**Nếu bạn không là thành viên bang {bang_name} hãy bấm nút hoặc thả reaction bên dưới:**\n"
                "🥷 - **Bạn bè tới chơi**"
            )
        )
        btn_guest = discord.ui.Button(
            label="Bạn bè tới chơi",
            style=discord.ButtonStyle.secondary,
            custom_id="welcome:guest_role",
        )
        btn_guest.callback = self.on_guest_click
        row2 = discord.ui.ActionRow()
        row2.add_item(btn_guest)
        box2.add_item(row2)
        self.add_item(box2)

    async def on_member_click(self, interaction: discord.Interaction):
        me = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY ign ASC LIMIT 1",
            (interaction.user.id,),
        ).fetchone()
        if me:
            await interaction.response.send_message(
                view=ProfileLayout(me, header_title="Bạn Đã Là Thành Viên Bang"),
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(RequestJoinModal())

    async def on_guest_click(self, interaction: discord.Interaction):
        guest_role_id = get_setting("guest_role_id", "")
        if not guest_role_id or not interaction.guild:
            await interaction.response.send_message(
                "Quản trị viên chưa cài đặt Role **Bạn bè tới chơi**. Hãy nhờ Admin dùng lệnh `/bang_chaomung`.",
                ephemeral=True,
            )
            return

        role = interaction.guild.get_role(int(guest_role_id))
        if not role:
            await interaction.response.send_message("Role Bạn bè không còn tồn tại trên Server.", ephemeral=True)
            return

        member = interaction.user
        try:
            if role in member.roles:
                await member.remove_roles(role, reason="Hủy chọn Bạn bè tới chơi")
                await interaction.response.send_message(f"Đã gỡ role <@&{role.id}>.", ephemeral=True)
            else:
                await member.add_roles(role, reason="Chọn Bạn bè tới chơi")
                await interaction.response.send_message(
                    f"Chào mừng bạn tới chơi. Bạn đã được cấp role <@&{role.id}>.",
                    ephemeral=True,
                )
        except discord.HTTPException:
            await interaction.response.send_message(
                "Bot không đủ quyền cấp Role này (Hãy nhờ Admin kéo Role của Bot lên cao hơn Role Bạn bè trong cài đặt Server).",
                ephemeral=True,
            )
