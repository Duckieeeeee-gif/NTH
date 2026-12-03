import sqlite3

import discord

from app.client import get_main_guild, make_close_button
from app.config import now
from app.db import db, get_setting
from app.sects import get_sect, normalize_sect, sect_badge
from app.services.roles import SectPickerView, apply_sect_change, sect_options


def _can_edit(interaction: discord.Interaction, row) -> bool:
    return row["discord_id"] == interaction.user.id or interaction.permissions.manage_guild


async def _rename_member(interaction: discord.Interaction, row, new_ign: str) -> str:
    """Đổi tên ingame (khóa chính) + cập nhật NTK trỏ tới tên cũ + biệt danh Discord. Trả về ghi chú hoặc lỗi."""
    old_ign = row["ign"]
    clash = db.execute("SELECT ign FROM members WHERE ign = ?", (new_ign,)).fetchone()
    if clash and clash["ign"].lower() != old_ign.lower():
        return f"Không đổi được tên: đã có nhân vật **{clash['ign']}** trong danh sách bang."
    db.execute("UPDATE members SET ign = ?, updated_at = ? WHERE ign = ?", (new_ign, now(), old_ign))
    db.execute("UPDATE members SET ntk_partner = ? WHERE ntk_partner = ?", (new_ign, old_ign))
    db.commit()
    msg = f"Đã đổi tên ingame: **{old_ign}** -> **{new_ign}**"

    guild = interaction.guild or get_main_guild()
    if row["discord_id"] and guild and get_setting("auto_nickname", "1") == "1":
        try:
            member = guild.get_member(row["discord_id"]) or await guild.fetch_member(row["discord_id"])
            if member.display_name != new_ign:
                await member.edit(nick=new_ign[:32], reason="Đổi tên nhân vật trong bang")
                msg += "\nĐã đổi biệt danh Discord."
        except discord.HTTPException:
            msg += "\nChưa đổi được biệt danh Discord (Bot thiếu quyền hoặc bạn là chủ server)."
    return msg


class EditInfoModal(discord.ui.Modal):
    """Sửa tên ingame và môn phái của một nhân vật."""

    def __init__(self, row):
        super().__init__(title="Sửa thông tin nhân vật")
        self.ign = row["ign"]
        self.ign_input = discord.ui.TextInput(
            default=row["ign"],
            placeholder="Nhập đúng tên nhân vật trong game...",
            min_length=2,
            max_length=32,
            required=True,
        )
        self.clazz_select = discord.ui.Select(
            placeholder="Chọn môn phái...",
            options=sect_options(row["clazz"]),
            min_values=1,
            max_values=1,
        )
        self.add_item(discord.ui.Label(text="Tên ingame", component=self.ign_input))
        self.add_item(discord.ui.Label(text="Môn phái", component=self.clazz_select))

    async def on_submit(self, interaction: discord.Interaction):
        row = db.execute("SELECT * FROM members WHERE ign = ?", (self.ign,)).fetchone()
        if not row:
            await interaction.response.send_message("Nhân vật không còn tồn tại.", ephemeral=True)
            return
        if not _can_edit(interaction, row):
            await interaction.response.send_message(
                "Bạn chỉ sửa được thông tin nhân vật của chính mình.", ephemeral=True
            )
            return

        await interaction.response.defer()
        notes = []
        ign = row["ign"]
        new_ign = " ".join(self.ign_input.value.split())
        if new_ign and new_ign != ign:
            note = await _rename_member(interaction, row, new_ign)
            notes.append(note)
            if not note.startswith("Không đổi được"):
                ign = new_ign

        new_sect = normalize_sect(self.clazz_select.values[0]) if self.clazz_select.values else ""
        if new_sect and new_sect != normalize_sect(row["clazz"]):
            notes.append(await apply_sect_change(interaction, ign, new_sect))

        fresh = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
        if not notes:
            notes.append("-# Không có thay đổi nào.")
        if fresh:
            await interaction.edit_original_response(
                view=ProfileLayout(fresh, header_title="Đã Cập Nhật Thông Tin", extra_notes=notes)
            )
        else:
            await interaction.followup.send("\n".join(notes), ephemeral=True)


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

        btn_edit = discord.ui.Button(label="Sửa thông tin", emoji="✏️", style=discord.ButtonStyle.secondary)

        async def on_edit(interaction: discord.Interaction):
            fresh = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
            if not fresh:
                await interaction.response.send_message("Nhân vật không còn tồn tại.", ephemeral=True)
                return
            if not _can_edit(interaction, fresh):
                await interaction.response.send_message(
                    "Bạn chỉ sửa được thông tin nhân vật của chính mình.", ephemeral=True
                )
                return
            if hasattr(discord.ui, "Label"):
                await interaction.response.send_modal(EditInfoModal(fresh))
            else:
                # discord.py cũ chưa hỗ trợ Select trong Modal: chỉ đổi được môn phái
                await interaction.response.send_message(
                    view=SectPickerView(fresh["ign"], fresh["clazz"]), ephemeral=True
                )

        btn_edit.callback = on_edit
        action_row = discord.ui.ActionRow()
        action_row.add_item(btn_edit)
        action_row.add_item(make_close_button(self))
        box.add_item(action_row)
        box.add_item(discord.ui.TextDisplay(f"-# Cập nhật lần cuối: {row['updated_at']} · Nghịch Thủy Hàn"))
        self.add_item(box)
