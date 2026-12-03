import sqlite3

import discord

from app.client import make_close_button
from app.db import db
from app.sects import get_sect, sect_badge
from app.services.roles import SectPickerView


class ProfileLayout(discord.ui.LayoutView):
    """Thẻ Hồ Sơ Nhân Vật (Components V2)."""

    def __init__(self, row: sqlite3.Row, header_title: str = "Hồ Sơ Bang Chúng", extra_notes: list[str] = None):
        super().__init__(timeout=300)
        ign = row["ign"]
        sect = get_sect(row["clazz"])
        who = f"<@{row['discord_id']}>" if row["discord_id"] else "*Chưa liên kết Discord*"
        ntk = f"**{row['ntk_partner']}**" if row["ntk_partner"] else "*Chưa gắn*"

        box = discord.ui.Container(accent_colour=discord.Colour(sect.color))
        box.add_item(
            discord.ui.TextDisplay(
                f"## {header_title}\n### {sect_badge(row['clazz'])} {ign} · {row['clazz']} (*{sect.role}*)"
            )
        )
        box.add_item(discord.ui.Separator())

        stats_text = f"**Nhất Tuyến Khiên:** {ntk}\n**Discord:** {who}"
        if extra_notes:
            stats_text += "\n" + "\n".join(extra_notes)
        box.add_item(discord.ui.TextDisplay(stats_text))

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
