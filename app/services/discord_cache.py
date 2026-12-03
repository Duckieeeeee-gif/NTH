import asyncio
import time

import discord

from app.client import bot
from app.db import db, upsert_discord_name

NAME_CACHE_TTL = 3 * 24 * 3600


def get_discord_names(ids) -> dict:
    """Trả về {discord_id: (username, tên hiển thị)} từ bộ nhớ đệm."""
    ids = [int(i) for i in ids if i]
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = db.execute(
        f"SELECT discord_id, username, display_name FROM discord_names WHERE discord_id IN ({marks})",
        ids,
    ).fetchall()
    return {r["discord_id"]: (r["username"], r["display_name"]) for r in rows}


def uncached_discord_ids(ids) -> list:
    ids = [int(i) for i in ids if i]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    cutoff = int(time.time()) - NAME_CACHE_TTL
    fresh = {
        r[0]
        for r in db.execute(
            f"SELECT discord_id FROM discord_names WHERE updated_at >= ? AND discord_id IN ({marks})",
            [cutoff, *ids],
        )
    }
    return [i for i in ids if i not in fresh]


async def ensure_discord_names(ids):
    """Hỏi Discord username của những ID chưa có trong bộ nhớ đệm."""
    missing = uncached_discord_ids(ids)
    if not missing:
        return

    async def fetch(i):
        try:
            u = await bot.fetch_user(i)
            return i, u.name, (u.global_name or u.name)
        except discord.HTTPException:
            return i, "", ""

    results = await asyncio.gather(*(fetch(i) for i in missing))
    ts = int(time.time())
    for i, name, disp in results:
        upsert_discord_name(i, name, disp, ts)
    db.commit()
