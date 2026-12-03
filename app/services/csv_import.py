import csv
import io
import json
import re
import time

import discord

from app.client import make_close_button
from app.config import fold, now
from app.db import db, get_setting, set_setting, upsert_member
from app.sects import normalize_sect


def get_pending_demotions() -> list:
    try:
        data = json.loads(get_setting("pending_demotions", "[]") or "[]")
    except json.JSONDecodeError:
        return []
    return [d for d in data if isinstance(d, dict) and d.get("discord_id")]


def set_pending_demotions(items: list):
    set_setting("pending_demotions", json.dumps(items, ensure_ascii=False))


def add_pending_demotions(new_items: list):
    cur = {d["discord_id"]: d for d in get_pending_demotions()}
    for d in new_items:
        cur[d["discord_id"]] = d
    set_pending_demotions(list(cur.values()))


def effective_pending() -> list:
    """Bỏ những người vừa được gán lại nhân vật khác (vd: chỉ đổi tên trong game)."""
    linked = {
        r[0]
        for r in db.execute("SELECT DISTINCT discord_id FROM members WHERE discord_id IS NOT NULL")
    }
    return [d for d in get_pending_demotions() if d["discord_id"] not in linked]


def process_csv_import(raw_text: str, xoa_nguoi_da_roi: bool = True) -> dict:
    raw = raw_text.replace(";", ",").replace("\t", ",")
    before_count = db.execute("SELECT COUNT(*) FROM members").fetchone()[0]

    added_names = []
    updated_count = 0
    seen = set()

    for cols in csv.reader(io.StringIO(raw)):
        cols = [c.strip() for c in cols]
        if len(cols) == 1 and "," in cols[0]:
            cols = [c.strip() for c in next(csv.reader([cols[0]]))]
        if not cols or not cols[0]:
            continue
        ten = " ".join(cols[0].split())
        if fold(ten) in ("ten", "ign", "name", "nhan vat", "ten nhan vat"):
            continue
        # Hỗ trợ cả CSV mới (ten, mon_phai) lẫn CSV cũ (ten, luc_chien, mon_phai, cap_do)
        if len(cols) >= 3 and re.search(r"\d", cols[1]):
            clazz = normalize_sect(cols[2]) if cols[2] else "?"
        elif len(cols) >= 2 and cols[1] and not re.search(r"^\d+$", cols[1].replace(",", "").replace(".", "")):
            clazz = normalize_sect(cols[1])
        else:
            clazz = "?"

        exists = db.execute("SELECT 1 FROM members WHERE ign = ?", (ten,)).fetchone()
        if not exists:
            # Cùng người nhưng khác dấu / hoa thường / khoảng trắng: đổi tên theo file game, giữ liên kết
            key = fold(ten).replace(" ", "")
            hits = [
                r["ign"] for r in db.execute("SELECT ign FROM members").fetchall()
                if fold(r["ign"]).replace(" ", "") == key and r["ign"].lower() not in seen
            ]
            if len(hits) == 1:
                db.execute("UPDATE members SET ign = ? WHERE ign = ?", (ten, hits[0]))
                db.execute("UPDATE members SET ntk_partner = ? WHERE ntk_partner = ?", (ten, hits[0]))
                exists = True

        seen.add(ten.lower())
        upsert_member(ten, 0, clazz, 1, now(), discord_id=None, update_discord_id=False)
        if exists:
            updated_count += 1
        else:
            added_names.append(f"{ten} ({clazz})")
    db.commit()

    removed_names = []
    left_links = []
    safety_blocked = False

    if xoa_nguoi_da_roi and seen:
        current = db.execute("SELECT ign, clazz, discord_id FROM members").fetchall()
        missing = [r for r in current if " ".join(r["ign"].split()).lower() not in seen]
        if before_count > 0 and len(seen) < before_count * 0.5:
            safety_blocked = True
        elif missing:
            for r in missing:
                removed_names.append(f"{r['ign']} ({r['clazz']})")
                if r["discord_id"]:
                    left_links.append({"ign": r["ign"], "discord_id": r["discord_id"]})
                db.execute("DELETE FROM members WHERE ign = ?", (r["ign"],))
            db.execute(
                "DELETE FROM rsvp WHERE discord_id NOT IN (SELECT discord_id FROM members WHERE discord_id IS NOT NULL)"
            )
            db.commit()
            still_linked = {
                r[0]
                for r in db.execute("SELECT DISTINCT discord_id FROM members WHERE discord_id IS NOT NULL")
            }
            add_pending_demotions([item for item in left_links if item["discord_id"] not in still_linked])

    diff_data = {
        "sync_time": now(),
        "sync_ts": int(time.time()),
        "added": added_names,
        "removed": removed_names,
        "updated": updated_count,
        "total_in_file": len(seen),
        "safety_blocked": safety_blocked,
    }
    set_setting("latest_csv_diff", json.dumps(diff_data, ensure_ascii=False))
    return diff_data


def build_import_result_layout(
    diff: dict, title: str = "## Nhập Danh Sách Bang Thành Công", closable: bool = False
) -> discord.ui.LayoutView:
    from app.ui.demote import DemoteLayout

    view = discord.ui.LayoutView(timeout=300)
    box = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71))
    box.add_item(discord.ui.TextDisplay(title))
    box.add_item(
        discord.ui.TextDisplay(
            f"**Thành viên mới:** `{len(diff['added'])}` người\n"
            f"**Cập nhật chỉ số:** `{diff['updated']}` người\n"
            f"**Đã rời bang:** `{len(diff['removed'])}` người\n"
            f"**Tổng quân số trong file:** `{diff['total_in_file']}` người"
        )
    )

    if diff["added"]:
        shown_add = ", ".join(diff["added"][:20])
        more_add = f" … (+{len(diff['added']) - 20})" if len(diff["added"]) > 20 else ""
        box.add_item(discord.ui.Separator())
        box.add_item(discord.ui.TextDisplay(f"**Gia nhập bang:** {shown_add}{more_add}"))

    if diff["safety_blocked"]:
        box.add_item(discord.ui.Separator())
        box.add_item(
            discord.ui.TextDisplay(
                "**Chốt an toàn:** File có ít hơn 50% quân số hiện tại nên bot **không tự động xóa** để tránh xóa nhầm."
            )
        )
    elif diff["removed"]:
        shown_rem = ", ".join(diff["removed"][:20])
        more_rem = f" … (+{len(diff['removed']) - 20})" if len(diff["removed"]) > 20 else ""
        box.add_item(discord.ui.Separator())
        box.add_item(discord.ui.TextDisplay(f"**Đã xóa người rời bang:** {shown_rem}{more_rem}"))

    box.add_item(
        discord.ui.TextDisplay(
            f"-# Đồng bộ lúc {diff['sync_time']} · Dữ liệu đã sẵn sàng cho bản tin sáng Thứ 2"
        )
    )
    pend = effective_pending()
    if pend:
        box.add_item(discord.ui.Separator())
        box.add_item(
            discord.ui.TextDisplay(
                f"**{len(pend)}** người đã rời bang vẫn còn role thành viên trên Discord. "
                "Bấm nút bên dưới để xem và hạ quyền (gỡ role bang, cấp role **Kẻ lạ mặt**)."
            )
        )
        btn_demote = discord.ui.Button(
            label=f"Hạ quyền {len(pend)} người rời bang", style=discord.ButtonStyle.danger
        )

        async def open_demote(inter: discord.Interaction):
            await inter.response.send_message(view=DemoteLayout(), ephemeral=True)

        btn_demote.callback = open_demote
        demote_row = discord.ui.ActionRow()
        demote_row.add_item(btn_demote)
        if closable:
            demote_row.add_item(make_close_button(view))
        box.add_item(demote_row)
    elif closable:
        close_row = discord.ui.ActionRow()
        close_row.add_item(make_close_button(view))
        box.add_item(close_row)

    view.add_item(box)
    return view
