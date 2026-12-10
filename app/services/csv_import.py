import csv
import io
import json
import re
import time
from datetime import datetime, timedelta

import discord

from app.client import make_close_button
from app.config import VN, fold, now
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


def _days_to_join_day(days: int) -> str:
    return (datetime.now(VN).date() - timedelta(days=days)).isoformat()


def _day_gap(a: str, b: str) -> int:
    try:
        return abs((datetime.fromisoformat(a).date() - datetime.fromisoformat(b).date()).days)
    except (TypeError, ValueError):
        return 999


def _parse_extra(extras: list) -> tuple:
    """Cột phụ: số ngày trong bang (47), ngày vào bang (2026-10-28 / 28/10/2026) hoặc tên cũ."""
    join_day, ten_cu = None, ""
    for extra in extras:
        if not extra:
            continue
        if re.fullmatch(r"\d+\s*(ngày|ngay|d)?", extra, re.I):
            join_day = _days_to_join_day(int(re.match(r"\d+", extra).group()))
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", extra):
            join_day = extra
        elif re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", extra):
            d, m, y = (int(x) for x in extra.split("/"))
            join_day = f"{y:04d}-{m:02d}-{d:02d}"
        else:
            ten_cu = " ".join(extra.split())
    return join_day, ten_cu


def process_csv_import(raw_text: str, xoa_nguoi_da_roi: bool = True) -> dict:
    """
    Cột: ten, mon_phai, [ngay_vao_bang], [ten_cu]   (vẫn đọc được file cũ: ten, luc_chien, mon_phai, cap_do, ...)
    - ngay_vao_bang: số ngày trong bang như trong game (vd 47) hoặc ngày (2026-10-28).
      Bot dùng nó để tự nhận ra người ĐỔI TÊN trong game và giữ liên kết Discord.
    - ten_cu: tên cũ (không bắt buộc) để chỉ định đổi tên thủ công.
    """
    raw = raw_text.replace(";", ",").replace("\t", ",")
    existing = {r["ign"]: r for r in db.execute("SELECT * FROM members").fetchall()}
    before_count = len(existing)

    # ---------- 1) Đọc file ----------
    rows = []
    for cols in csv.reader(io.StringIO(raw)):
        cols = [c.strip() for c in cols]
        if len(cols) == 1 and "," in cols[0]:
            cols = [c.strip() for c in next(csv.reader([cols[0]]))]
        if not cols or not cols[0]:
            continue
        ten = " ".join(cols[0].split())
        if fold(ten) in ("ten", "ign", "name", "nhan vat", "ten nhan vat"):
            continue
        if len(cols) >= 3 and re.search(r"\d", cols[1]):                    # file cũ
            clazz = normalize_sect(cols[2]) if cols[2] else "?"
            extras = cols[4:]
        elif len(cols) >= 2 and cols[1] and not re.search(r"^\d+$", cols[1].replace(",", "").replace(".", "")):
            clazz = normalize_sect(cols[1])                                  # file mới
            extras = cols[2:]
        else:
            clazz, extras = "?", cols[2:]
        join_day, ten_cu = _parse_extra(extras)
        rows.append({"ten": ten, "clazz": clazz, "join_day": join_day, "ten_cu": ten_cu, "target": None, "how": ""})

    claimed = set()

    def claim(r, ign, how=""):
        r["target"], r["how"] = ign, how
        claimed.add(ign)

    # ---------- 2) Khớp chắc chắn: đúng tên / tên bị game cắt / khác dấu / cột tên cũ ----------
    for r in rows:
        ten = r["ten"]
        if ten.endswith(("...", "…")):
            stem = ten.rstrip(".… ")
            hits = [i for i in existing if i.startswith(stem) and i not in claimed]
            if len(hits) == 1:
                r["ten"] = ten = hits[0]
        same = [i for i in existing if i.lower() == ten.lower() and i not in claimed]
        if len(same) == 1:
            claim(r, same[0])
            continue
        if r["ten_cu"] and r["ten_cu"] in existing and r["ten_cu"] not in claimed:
            claim(r, r["ten_cu"], "tên cũ")
            continue
        key = fold(ten).replace(" ", "")
        hits = [i for i in existing if fold(i).replace(" ", "") == key and i not in claimed]
        if len(hits) == 1:
            claim(r, hits[0])

    # ---------- 3) Tự nhận người ĐỔI TÊN theo ngày vào bang ----------
    unclaimed = [existing[i] for i in existing if i not in claimed]
    picks = {}
    for idx, r in enumerate(rows):
        if r["target"] or not r["join_day"]:
            continue
        cands = [m for m in unclaimed if m["join_day"] and _day_gap(m["join_day"], r["join_day"]) <= 1]
        if len(cands) > 1:  # nhiều người vào cùng ngày -> ưu tiên cùng môn phái
            cands = [m for m in cands if normalize_sect(m["clazz"]) == r["clazz"]] or cands
        if len(cands) == 1:
            picks[idx] = cands[0]["ign"]
    count = {}
    for ign in picks.values():
        count[ign] = count.get(ign, 0) + 1
    for idx, ign in picks.items():
        if count[ign] == 1 and ign not in claimed:
            claim(rows[idx], ign, "ngày vào bang")

    # ---------- 4) Ghi vào dữ liệu ----------
    added_names, renamed_names, updated_count, seen = [], [], 0, set()
    for r in rows:
        ten, old = r["ten"], r["target"]
        if old and old != ten:
            db.execute("UPDATE members SET ign = ? WHERE ign = ?", (ten, old))
            db.execute("UPDATE members SET ntk_partner = ? WHERE ntk_partner = ?", (ten, old))
            if r["how"]:
                renamed_names.append(f"{old} ➜ {ten}")
        upsert_member(ten, 0, r["clazz"], 1, now(), discord_id=None, update_discord_id=False)
        if r["join_day"]:
            db.execute("UPDATE members SET join_day = ? WHERE ign = ?", (r["join_day"], ten))
        seen.add(ten.lower())
        if old:
            updated_count += 1
        else:
            added_names.append(f"{ten} ({r['clazz']})")
    db.commit()

    # ---------- 5) Người không còn trong file ----------
    removed_names, left_links, safety_blocked = [], [], False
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
        "renamed": renamed_names,
        "updated": updated_count,
        "total_in_file": len(seen),
        "safety_blocked": safety_blocked,
    }
    set_setting("latest_csv_diff", json.dumps(diff_data, ensure_ascii=False))
    return diff_data


# =====================================================
#   TỰ ĐỘNG HẠ QUYỀN NGƯỜI RỜI BANG SAU KHI NHẬP DANH SÁCH
# =====================================================
def auto_demote_enabled() -> bool:
    return get_setting("auto_demote", "1") == "1"


async def auto_demote_left_members(guild) -> str:
    """Gỡ role bang + role môn phái, cấp Kẻ lạ mặt (nếu đã chọn) cho người rời bang. Không kick. Trả về ghi chú."""
    if not guild or not auto_demote_enabled():
        return ""
    from app.services.roles import sync_sect_role

    stranger_id = get_setting("stranger_role_id", "")
    stranger = guild.get_role(int(stranger_id)) if stranger_id else None
    member_id = get_setting("member_role_id", "")
    member_role = guild.get_role(int(member_id)) if member_id else None

    done, gone, failed, remaining = [], [], [], []
    for p in effective_pending():
        did = p["discord_id"]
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
                await m.remove_roles(member_role, reason="Đã rời bang (tự động theo danh sách mới)")
            if stranger and stranger not in m.roles:
                await m.add_roles(stranger, reason="Đã rời bang (tự động theo danh sách mới)")
            if m.nick and fold(m.nick) == fold(p["ign"]):
                await m.edit(nick=None, reason="Đã rời bang, trả lại biệt danh")
            await sync_sect_role(guild, did)  # không còn nhân vật -> gỡ role môn phái
            done.append(p)
        except discord.HTTPException:
            failed.append(p)
            remaining.append(p)
    set_pending_demotions(remaining)

    parts = []
    if done:
        parts.append(
            f"**Đã tự động hạ quyền {len(done)} người rời bang:** "
            + ", ".join(f"<@{p['discord_id']}> ({p['ign']})" for p in done[:25])
        )
        if not stranger:
            parts.append("-# Chưa chọn role Kẻ lạ mặt nên bot chỉ gỡ role bang. Chọn 1 lần ở `/xu_ly_roi_bang`.")
    if gone:
        parts.append(f"{len(gone)} người đã tự rời server Discord.")
    if failed:
        parts.append(f"Chưa hạ quyền được {len(failed)} người: kéo role của Bot lên cao hơn, rồi gõ `/xu_ly_roi_bang`.")
    return "\n".join(parts)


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

    if diff.get("renamed"):
        box.add_item(discord.ui.Separator())
        box.add_item(
            discord.ui.TextDisplay("**Đổi tên (giữ liên kết Discord):** " + ", ".join(diff["renamed"][:25]))
        )

    if diff.get("auto_note"):
        box.add_item(discord.ui.Separator())
        box.add_item(discord.ui.TextDisplay(diff["auto_note"]))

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
