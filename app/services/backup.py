import io
import os
import sqlite3
import time
from datetime import datetime

import discord

from app.client import bot
from app.config import VN, log
from app.db import DBOperationalError, db, get_setting, set_setting


def make_backup_file() -> discord.File:
    """Chụp nhanh toàn bộ dữ liệu bot (an toàn ngay cả khi bot đang chạy)."""
    stamp = datetime.now(VN).strftime("%Y%m%d_%H%M")
    buf_path = f"players_backup_{stamp}.db"
    dst = sqlite3.connect(buf_path)
    try:
        db.backup(dst)
    finally:
        dst.close()
    with open(buf_path, "rb") as f:
        data = f.read()
    try:
        os.remove(buf_path)
    except OSError:
        pass
    return discord.File(io.BytesIO(data), filename=buf_path)


async def send_backup_to_admin(reason: str = "Sao lưu tự động hằng tuần") -> bool:
    admin_id = get_setting("admin_id", "")
    if not admin_id:
        return False
    try:
        user = bot.get_user(int(admin_id)) or await bot.fetch_user(int(admin_id))
        await user.send(
            content=(
                f"**{reason}** · <t:{int(time.time())}:F>\n"
                "-# Giữ file này cẩn thận. Muốn khôi phục: dùng lệnh `/phuchoi_db` hoặc đổi tên file thành `players.db`."
            ),
            file=make_backup_file(),
        )
        set_setting("last_backup_ts", str(int(time.time())))
        return True
    except (discord.HTTPException, OSError, sqlite3.Error, *DBOperationalError) as e:
        log.error("Không gửi được bản sao lưu: %r", e)
        return False
