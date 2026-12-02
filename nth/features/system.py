import os
import secrets
import sqlite3
import time

import discord
from discord import app_commands

from nth.client import bot
from nth.db import backend_label, db, get_setting, import_sqlite_db, set_setting
from nth.features.events import EventLayout, refresh_message
from nth.services.backup import make_backup_file
from nth.ui.help_view import HelpLayout


@bot.tree.command(name="saoluu", description="(Admin) Tải ngay bản sao lưu toàn bộ dữ liệu bot (players.db)")
@app_commands.default_permissions(manage_guild=True)
async def saoluu(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    last = get_setting("last_backup_ts", "")
    note = f"\n-# DB đang chạy: `{backend_label()}`" + (f" · Sao lưu tự động gần nhất: <t:{last}:R>" if last else "")
    await interaction.followup.send(
        content=(
            "**Bản sao lưu dữ liệu bot**\n"
            "Gồm danh sách bang, báo danh, sự kiện, PVP/PVE, lịch sử quay thưởng và cài đặt."
            + note
        ),
        file=make_backup_file(),
        ephemeral=True,
    )
    set_setting("last_backup_ts", str(int(time.time())))


@bot.tree.command(
    name="phuchoi_db",
    description="(Admin) Nạp lại dữ liệu từ players.db trong repo hoặc file .db sao lưu lên DB đang chạy",
)
@app_commands.describe(
    file="File .db từ /saoluu (Bỏ trống = nạp từ players.db có sẵn trên server/repo)",
    che_do="Cách nạp dữ liệu (Mặc định: Gộp giữ cả dữ liệu mới nhất)",
)
@app_commands.choices(
    che_do=[
        app_commands.Choice(name="Gộp (giữ dữ liệu mới nhất trên Discord + thêm từ file .db)", value="gop"),
        app_commands.Choice(name="Thay thế toàn bộ từ file .db", value="thay_the"),
    ]
)
@app_commands.default_permissions(manage_guild=True)
async def phuchoi_db(
    interaction: discord.Interaction,
    file: discord.Attachment = None,
    che_do: app_commands.Choice[str] = None,
):
    await interaction.response.defer(ephemeral=True)
    mode = che_do.value if che_do else "gop"
    tmp_path = None
    try:
        if file is not None:
            if file.size > 20 * 1024 * 1024:
                await interaction.followup.send("File quá lớn (tối đa 20MB).", ephemeral=True)
                return
            data = await file.read()
            tmp_path = f"restore_tmp_{int(time.time())}_{secrets.token_hex(4)}.db"
            with open(tmp_path, "wb") as f:
                f.write(data)
            src_conn = sqlite3.connect(tmp_path)
        else:
            if not os.path.exists("players.db"):
                await interaction.followup.send(
                    "Không tìm thấy file `players.db` trên server. Hãy đính kèm file `.db` vào lệnh.",
                    ephemeral=True,
                )
                return
            src_conn = sqlite3.connect("file:players.db?mode=ro", uri=True)
        src_conn.row_factory = sqlite3.Row

        try:
            import_sqlite_db(src_conn, mode=mode)
        finally:
            src_conn.close()
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    open_evs = db.execute("SELECT * FROM events WHERE closed = 0 AND message_id IS NOT NULL").fetchall()
    refreshed = 0
    for ev in open_evs:
        bot.add_view(EventLayout(ev["id"], disabled=False))
        await refresh_message(ev)
        refreshed += 1

    m_cnt = db.execute("SELECT COUNT(*) FROM members").fetchone()[0]
    e_cnt = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    r_cnt = db.execute("SELECT COUNT(*) FROM rsvp").fetchone()[0]
    await interaction.followup.send(
        f"**Đã đồng bộ dữ liệu ({'Gộp' if mode == 'gop' else 'Thay thế'})**\n"
        f"- Database đang chạy: `{backend_label()}`\n"
        f"- Thành viên: **{m_cnt}** · Sự kiện: **{e_cnt}** · Lượt báo danh: **{r_cnt}**\n"
        f"- Đã làm mới **{refreshed}** bảng Bang Chiến đang mở trên Discord.",
        ephemeral=True,
    )


@bot.tree.command(name="huongdan", description="Xem hướng dẫn và toàn bộ lệnh của bot bang hội")
async def huongdan(interaction: discord.Interaction):
    is_admin = bool(interaction.guild and interaction.permissions.manage_guild)
    await interaction.response.send_message(view=HelpLayout(is_admin), ephemeral=True)
