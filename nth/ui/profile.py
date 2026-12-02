import sqlite3

import discord

from nth.client import make_close_button
from nth.config import now, to_int
from nth.db import db, get_member_rank
from nth.sects import get_sect, sect_badge
from nth.services.roles import SectPickerView


class UpdateStatsModal(discord.ui.Modal):
    def __init__(self, ign: str, current_power: int, current_level: int):
        super().__init__(title=f"Cập nhật chỉ số: {ign[:22]}")
        self.ign = ign

        self.power_input = discord.ui.TextInput(
            label="Lực chiến mới (VD: 165000 hoặc 165,000)",
            placeholder="Ví dụ: 165000",
            default=str(current_power),
            min_length=1,
            max_length=12,
            required=True,
        )
        self.level_input = discord.ui.TextInput(
            label="Cấp độ nhân vật (Level)",
            placeholder="Ví dụ: 69",
            default=str(current_level),
            min_length=1,
            max_length=4,
            required=True,
        )
        self.add_item(self.power_input)
        self.add_item(self.level_input)

    async def on_submit(self, interaction: discord.Interaction):
        new_power = to_int(self.power_input.value, -1)
        new_level = to_int(self.level_input.value, -1)
        if new_power < 0 or new_level <= 0:
            await interaction.response.send_message("Số liệu nhập vào không hợp lệ.", ephemeral=True)
            return

        db.execute(
            "UPDATE members SET power = ?, level = ?, updated_at = ? WHERE ign = ?",
            (new_power, new_level, now(), self.ign),
        )
        db.commit()

        row = db.execute("SELECT * FROM members WHERE ign = ?", (self.ign,)).fetchone()
        profile_view = ProfileLayout(row, header_title="Đã Cập Nhật Chỉ Số Thành Công")
        await interaction.response.edit_message(view=profile_view)


class ProfileLayout(discord.ui.LayoutView):
    """Thẻ Hồ Sơ Nhân Vật (Components V2)."""

    def __init__(self, row: sqlite3.Row, header_title: str = "Hồ Sơ Bang Chúng", extra_notes: list[str] = None):
        super().__init__(timeout=300)
        ign = row["ign"]
        sect = get_sect(row["clazz"])
        rank, total = get_member_rank(ign)
        who = f"<@{row['discord_id']}>" if row["discord_id"] else "*Chưa liên kết Discord*"
        ntk = f"**{row['ntk_partner']}**" if row["ntk_partner"] else "*Chưa gắn*"

        box = discord.ui.Container(accent_colour=discord.Colour(sect.color))
        box.add_item(
            discord.ui.TextDisplay(
                f"## {header_title}\n### {sect_badge(row['clazz'])} {ign} · {row['clazz']} (*{sect.role}*)"
            )
        )
        box.add_item(discord.ui.Separator())

        stats_text = (
            f"**Lực chiến:** `{row['power']:,}`\n"
            f"**Xếp hạng bang:** `#{rank} / {total}`\n"
            f"**Cấp độ:** `Lv.{row['level']}`\n"
            f"**Nhất Tuyến Khiên:** {ntk}\n"
            f"**Discord:** {who}"
        )
        if extra_notes:
            stats_text += "\n" + "\n".join(extra_notes)

        btn_edit = discord.ui.Button(label="Sửa Lực Chiến", style=discord.ButtonStyle.primary)

        async def on_edit(interaction: discord.Interaction):
            fresh = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
            if not fresh:
                await interaction.response.send_message("Nhân vật không còn tồn tại.", ephemeral=True)
                return
            if fresh["discord_id"] != interaction.user.id and not interaction.permissions.manage_guild:
                await interaction.response.send_message(
                    "Bạn chỉ có thể chỉnh sửa chỉ số nhân vật của chính mình.", ephemeral=True
                )
                return
            await interaction.response.send_modal(
                UpdateStatsModal(fresh["ign"], fresh["power"], fresh["level"])
            )

        btn_edit.callback = on_edit
        box.add_item(discord.ui.Section(discord.ui.TextDisplay(stats_text), accessory=btn_edit))

        btn_sect = discord.ui.Button(label="Đổi môn phái", style=discord.ButtonStyle.secondary)

        async def on_sect(interaction: discord.Interaction):
            fresh = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
            if not fresh:
                await interaction.response.send_message("Nhân vật không còn tồn tại.", ephemeral=True)
                return
            if fresh["discord_id"] != interaction.user.id and not interaction.permissions.manage_guild:
                await interaction.response.send_message(
                    "Bạn chỉ đổi được môn phái của nhân vật của chính mình.", ephemeral=True
                )
                return
            await interaction.response.send_message(
                view=SectPickerView(fresh["ign"], fresh["clazz"]), ephemeral=True
            )

        btn_sect.callback = on_sect
        sect_row = discord.ui.ActionRow()
        sect_row.add_item(btn_sect)
        sect_row.add_item(make_close_button(self))
        box.add_item(sect_row)
        box.add_item(discord.ui.TextDisplay(f"-# Cập nhật lần cuối: {row['updated_at']} · Nghịch Thủy Hàn"))
        self.add_item(box)
