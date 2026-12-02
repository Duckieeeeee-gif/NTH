import csv
import io
import sqlite3
from datetime import datetime

import discord
from discord import app_commands

from nth.client import bot, make_close_button, simple_layout
from nth.config import VN, fold, now, rank_badge
from nth.db import db, get_member_rank, set_setting
from nth.sects import SECTS, sect_badge, sect_matches_query, sect_plain_tag
from nth.services.csv_import import build_import_result_layout, effective_pending, process_csv_import
from nth.services.roles import (
    apply_sect_change,
    ensure_sect_roles,
    get_sect_role_map,
    grant_member_role_and_nick,
    sync_all_sect_roles,
)
from nth.ui.demote import DemoteLayout
from nth.ui.member_list import ListLayout
from nth.ui.picker import InteractiveMemberPicker, SearchNameModal
from nth.ui.profile import ProfileLayout
from nth.ui.welcome import WelcomeGuildLayout


def member_choices(current: str, only_free: bool = False, owner_id: int = None):
    key = fold(current)
    rows = db.execute("SELECT * FROM members ORDER BY power DESC, ign ASC").fetchall()
    out = []
    for r in rows:
        if owner_id is not None and r["discord_id"] != owner_id:
            continue
        if only_free and r["discord_id"]:
            continue
        if key and key not in fold(r["ign"]) and not sect_matches_query(r["clazz"], key):
            continue
        out.append(r)
    return out


def format_autocomplete_label(r: sqlite3.Row) -> str:
    status_txt = "Đã nhận" if r["discord_id"] else "Trống"
    return f"{sect_plain_tag(r['clazz'])} {r['ign']} — LC {r['power']:,} ({status_txt})"[:100]


@bot.tree.command(
    name="baodanh",
    description="Báo danh: Mở giao diện chọn tên nhân vật hoặc gõ tên trực tiếp",
)
@app_commands.describe(
    ten="(Không bắt buộc) Bỏ trống để mở ô tìm tên trực tiếp, hoặc gõ vài chữ để chọn",
    luc_chien="(Tuỳ chọn) Cập nhật luôn lực chiến mới nhất của bạn",
)
async def baodanh(
    interaction: discord.Interaction,
    ten: str = None,
    luc_chien: app_commands.Range[int, 0] = None,
):
    if not ten:
        picker = InteractiveMemberPicker(interaction.user.id, mode="baodanh", build_immediately=False)
        await interaction.response.send_modal(SearchNameModal(picker, is_initial=True))
        return

    ten = " ".join(ten.split())
    rows = db.execute("SELECT * FROM members").fetchall()
    if not rows:
        await interaction.response.send_message(
            "Danh sách bang hiện đang trống. Hãy nhờ Quản trị viên dùng lệnh `/nhap` trước.",
            ephemeral=True,
        )
        return

    matches = [r for r in rows if r["ign"].lower() == ten.lower()]
    if not matches:
        matches = [r for r in rows if fold(r["ign"]) == fold(ten)]

    if len(matches) != 1:
        picker = InteractiveMemberPicker(interaction.user.id, mode="baodanh", build_immediately=False)
        picker.search_query = ten
        picker.build_ui()
        await interaction.response.send_message(view=picker, ephemeral=True)
        return

    row = matches[0]
    uid = interaction.user.id

    if row["discord_id"] and row["discord_id"] != uid and not interaction.permissions.manage_guild:
        await interaction.response.send_message(
            f"Nhân vật **{row['ign']}** đã được <@{row['discord_id']}> báo danh trước đó.\n"
            "Nếu đây là nhân vật của bạn hoặc bị nhận nhầm, vui lòng báo Quản trị viên xử lý.",
            ephemeral=True,
        )
        return

    already = row["discord_id"] == uid
    power = luc_chien if luc_chien is not None else row["power"]
    db.execute("UPDATE members SET discord_id = NULL WHERE discord_id = ? AND ign != ?", (uid, row["ign"]))
    db.execute(
        "UPDATE members SET discord_id = ?, power = ?, updated_at = ? WHERE ign = ?",
        (uid, power, now(), row["ign"]),
    )
    db.commit()

    notes = await grant_member_role_and_nick(interaction.guild, uid, row["ign"])
    updated_row = db.execute("SELECT * FROM members WHERE ign = ?", (row["ign"],)).fetchone()
    header = "Cập Nhật Báo Danh" if already else "Báo Danh Thành Công"
    await interaction.response.send_message(
        view=ProfileLayout(updated_row, header_title=header, extra_notes=notes),
        ephemeral=True,
    )


@baodanh.autocomplete("ten")
async def baodanh_autocomplete(interaction: discord.Interaction, current: str):
    rows = member_choices(current)
    rows.sort(key=lambda r: (r["discord_id"] is not None, -r["power"], r["ign"]))
    return [app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100]) for r in rows[:25]]


@bot.tree.command(name="huybaodanh", description="Hủy liên kết nhân vật của bạn (khi chọn nhầm tên)")
@app_commands.describe(ten="Chọn nhân vật bạn muốn hủy báo danh")
async def huybaodanh(interaction: discord.Interaction, ten: str):
    ten = " ".join(ten.split())
    row = db.execute("SELECT * FROM members WHERE ign = ?", (ten,)).fetchone()
    if not row or (row["discord_id"] != interaction.user.id and not interaction.permissions.manage_guild):
        await interaction.response.send_message(
            "Bạn chưa báo danh nhân vật này (hoặc tên không chính xác).", ephemeral=True
        )
        return

    db.execute("UPDATE members SET discord_id = NULL WHERE ign = ?", (row["ign"],))
    db.commit()
    await interaction.response.send_message(
        f"Đã hủy liên kết Discord khỏi nhân vật **{row['ign']}** ({sect_badge(row['clazz'])} {row['clazz']}).",
        ephemeral=True,
    )


@huybaodanh.autocomplete("ten")
async def huybaodanh_autocomplete(interaction: discord.Interaction, current: str):
    if interaction.permissions.manage_guild:
        rows = [r for r in member_choices(current) if r["discord_id"]]
    else:
        rows = member_choices(current, owner_id=interaction.user.id)
    return [app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100]) for r in rows[:25]]


@bot.tree.command(name="tracuu", description="Xem thẻ hồ sơ chi tiết và thứ hạng của thành viên trong bang")
@app_commands.describe(ten="Gõ tên nhân vật hoặc môn phái cần tra cứu")
async def tracuu(interaction: discord.Interaction, ten: str):
    key = fold(ten)
    all_rows = db.execute("SELECT * FROM members ORDER BY power DESC").fetchall()
    rows = [r for r in all_rows if r["ign"].lower() == ten.lower()]
    if not rows:
        rows = [r for r in all_rows if key in fold(r["ign"]) or sect_matches_query(r["clazz"], key)][:10]

    if not rows:
        await interaction.response.send_message("Không tìm thấy thành viên nào khớp với từ khóa.", ephemeral=True)
        return

    if len(rows) == 1:
        await interaction.response.send_message(view=ProfileLayout(rows[0]), ephemeral=True)
        return

    view = discord.ui.LayoutView(timeout=180)
    box = discord.ui.Container(accent_colour=discord.Colour(0x3498DB))
    box.add_item(discord.ui.TextDisplay(f"## Kết Quả Tra Cứu: \"{ten}\" ({len(rows)} người)"))
    box.add_item(discord.ui.Separator())
    lines = []
    for r in rows:
        rank, _ = get_member_rank(r["ign"])
        who = f"<@{r['discord_id']}>" if r["discord_id"] else "*Chưa báo danh*"
        ntk = f" · NTK `{r['ntk_partner']}`" if r["ntk_partner"] else ""
        lines.append(
            f"{rank_badge(rank)} {sect_badge(r['clazz'])} **{r['ign']}** (Lv.{r['level']}) · LC **{r['power']:,}**{ntk} — {who}"
        )
    box.add_item(discord.ui.TextDisplay("\n".join(lines)))
    close_row = discord.ui.ActionRow()
    close_row.add_item(make_close_button(view))
    box.add_item(close_row)
    view.add_item(box)
    await interaction.response.send_message(view=view, ephemeral=True)


@tracuu.autocomplete("ten")
async def tracuu_autocomplete(interaction: discord.Interaction, current: str):
    rows = member_choices(current)
    return [app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100]) for r in rows[:25]]


@bot.tree.command(name="danhsach", description="Xem danh sách bang (Bảng màu ANSI / Thẻ chi tiết, lọc phái)")
async def danhsach(interaction: discord.Interaction):
    if db.execute("SELECT COUNT(*) FROM members").fetchone()[0] == 0:
        await interaction.response.send_message("Danh sách bang đang trống.", ephemeral=True)
        return
    view = ListLayout(interaction.user.id, filter_mode="all")
    await interaction.response.send_message(view=view, ephemeral=True)
    view.message = await interaction.original_response()


@bot.tree.command(name="chuabaodanh", description="Xem danh sách những thành viên chưa báo danh Discord")
async def chuabaodanh(interaction: discord.Interaction):
    pending = db.execute("SELECT COUNT(*) FROM members WHERE discord_id IS NULL").fetchone()[0]
    if pending == 0:
        await interaction.response.send_message(
            "100% thành viên trong bang đều đã báo danh Discord.", ephemeral=True
        )
        return
    view = ListLayout(interaction.user.id, filter_mode="pending")
    await interaction.response.send_message(view=view, ephemeral=True)
    view.message = await interaction.original_response()


@bot.tree.command(name="nhap", description="(Admin) Nhập hoặc cập nhật danh sách bang từ file CSV")
@app_commands.describe(
    file="File CSV gồm các cột: ten, luc_chien, mon_phai, cap_do",
    xoa_nguoi_da_roi="Bật = Xóa những người không còn trong file CSV (đã rời bang)",
)
@app_commands.default_permissions(manage_guild=True)
async def nhap(
    interaction: discord.Interaction,
    file: discord.Attachment,
    xoa_nguoi_da_roi: bool = True,
):
    if file.size > 1_000_000:
        await interaction.response.send_message("File quá lớn (tối đa 1MB).", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    raw = (await file.read()).decode("utf-8-sig", errors="replace")
    diff = process_csv_import(raw, xoa_nguoi_da_roi=xoa_nguoi_da_roi)
    await sync_all_sect_roles(interaction.guild)
    view = build_import_result_layout(diff, closable=True)
    await interaction.followup.send(view=view, ephemeral=True)


@bot.tree.command(name="xuat_csv", description="(Admin) Xuất danh sách thành viên bang hiện tại ra file CSV")
@app_commands.default_permissions(manage_guild=True)
async def xuat_csv(interaction: discord.Interaction):
    rows = db.execute("SELECT * FROM members ORDER BY power DESC, ign ASC").fetchall()
    if not rows:
        await interaction.response.send_message("Danh sách bang đang trống.", ephemeral=True)
        return

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ten", "luc_chien", "mon_phai", "cap_do", "discord_id", "nhat_tuyen_khien", "cap_nhat"])
    for r in rows:
        writer.writerow([
            r["ign"], r["power"], r["clazz"], r["level"],
            r["discord_id"] or "", r["ntk_partner"] or "", r["updated_at"],
        ])

    data = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
    filename = f"danh_sach_bang_{datetime.now(VN).strftime('%d_%m_%Y')}.csv"
    await interaction.response.send_message(
        content=f"Đã xuất danh sách **{len(rows)}** thành viên bang:",
        file=discord.File(data, filename=filename),
        ephemeral=True,
    )


@bot.tree.command(name="gan_nhanvat", description="(Admin) Gán trực tiếp nhân vật cho một thành viên Discord")
@app_commands.describe(
    ten="Chọn tên nhân vật trong bang",
    thanh_vien="Chọn tài khoản Discord của thành viên",
)
@app_commands.default_permissions(manage_guild=True)
async def gan_nhanvat(interaction: discord.Interaction, ten: str, thanh_vien: discord.Member):
    row = db.execute("SELECT * FROM members WHERE ign = ?", (ten.strip(),)).fetchone()
    if not row:
        await interaction.response.send_message("Không tìm thấy tên nhân vật này.", ephemeral=True)
        return
    db.execute(
        "UPDATE members SET discord_id = ?, updated_at = ? WHERE ign = ?",
        (thanh_vien.id, now(), row["ign"]),
    )
    db.commit()
    notes = await grant_member_role_and_nick(interaction.guild, thanh_vien.id, row["ign"])
    updated = db.execute("SELECT * FROM members WHERE ign = ?", (row["ign"],)).fetchone()
    await interaction.response.send_message(
        view=ProfileLayout(updated, header_title="Admin Đã Liên Kết Nhân Vật", extra_notes=notes),
        ephemeral=True,
    )


@gan_nhanvat.autocomplete("ten")
async def gan_nhanvat_autocomplete(interaction: discord.Interaction, current: str):
    rows = member_choices(current)
    return [app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100]) for r in rows[:25]]


@bot.tree.command(name="xoa", description="(Admin) Xóa một nhân vật khỏi danh sách bang")
@app_commands.describe(ten="Chọn tên nhân vật cần xóa")
@app_commands.default_permissions(manage_guild=True)
async def xoa(interaction: discord.Interaction, ten: str):
    cur = db.execute("DELETE FROM members WHERE ign = ?", (ten.strip(),))
    db.execute(
        "DELETE FROM rsvp WHERE discord_id NOT IN (SELECT discord_id FROM members WHERE discord_id IS NOT NULL)"
    )
    db.commit()
    msg = f"Đã xóa **{ten}** khỏi danh sách bang." if cur.rowcount else "Không tìm thấy tên nhân vật này."
    await interaction.response.send_message(msg, ephemeral=True)


@xoa.autocomplete("ten")
async def xoa_autocomplete(interaction: discord.Interaction, current: str):
    rows = member_choices(current)
    return [app_commands.Choice(name=format_autocomplete_label(r), value=r["ign"][:100]) for r in rows[:25]]


@bot.tree.command(
    name="xu_ly_roi_bang",
    description="(Admin) Xem & hạ quyền người đã rời bang (gỡ role bang, cấp role Kẻ lạ mặt)",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def xu_ly_roi_bang(interaction: discord.Interaction):
    if not effective_pending():
        await interaction.response.send_message(
            "Không có ai đang chờ hạ quyền. Lệnh này dùng sau khi `/nhap` phát hiện người rời bang.",
            ephemeral=True,
        )
        return
    await interaction.response.send_message(view=DemoteLayout(), ephemeral=True)


@bot.tree.command(
    name="tao_role_phai",
    description="(Admin) Tự tạo role cho mọi môn phái và gắn role phái cho thành viên",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def tao_role_phai(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    created, existing, failed = await ensure_sect_roles(interaction.guild)
    res = await sync_all_sect_roles(interaction.guild)
    mapping = get_sect_role_map()
    lines = ["## Role Môn Phái"]
    lines.append(" ".join(f"<@&{mapping[s.name]}>" for s in SECTS if mapping.get(s.name)))
    if created:
        lines.append(f"**Tạo mới:** {', '.join(created)}")
    if existing:
        lines.append(f"**Dùng role có sẵn:** {', '.join(existing)}")
    if failed:
        lines.append(f"**Không tạo được:** {', '.join(failed)} (Bot cần quyền *Manage Roles*)")
    lines.append(
        f"**Đồng bộ thành viên:** đổi role `{res['ok']}` · đã đúng `{res['same']}` · "
        f"lỗi `{res['fail']}` · không còn trong server `{res['skip']}`"
    )
    if res["fail"]:
        lines.append("-# Lỗi gắn role: vào Server Settings -> Roles, kéo role của Bot lên **trên** các role môn phái.")
    lines.append("-# Từ giờ bot tự đổi role khi thành viên đổi phái, báo danh, hoặc khi bạn nhập danh sách mới.")
    await interaction.followup.send(view=simple_layout("\n".join(lines), 0x9B59B6, closable=True), ephemeral=True)


@bot.tree.command(name="doiphai", description="Đổi môn phái nhân vật của bạn (bot tự đổi role môn phái)")
@app_commands.describe(mon_phai="Môn phái mới", nhan_vat="Nhân vật cần đổi (bỏ trống = nhân vật chính của bạn)")
@app_commands.choices(mon_phai=[app_commands.Choice(name=f"[{s.code}] {s.name}", value=s.name) for s in SECTS][:25])
@app_commands.guild_only()
async def doiphai(interaction: discord.Interaction, mon_phai: app_commands.Choice[str], nhan_vat: str = None):
    if nhan_vat:
        row = db.execute("SELECT * FROM members WHERE ign = ?", (" ".join(nhan_vat.split()),)).fetchone()
    else:
        row = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1", (interaction.user.id,)
        ).fetchone()
    if not row:
        await interaction.response.send_message(
            "Không tìm thấy nhân vật. Bạn cần **báo danh** trước (`/baodanh`).", ephemeral=True
        )
        return
    await interaction.response.defer(ephemeral=True)
    msg = await apply_sect_change(interaction, row["ign"], mon_phai.value)
    await interaction.followup.send(msg, ephemeral=True)


@doiphai.autocomplete("nhan_vat")
async def doiphai_autocomplete(interaction: discord.Interaction, current: str):
    if interaction.permissions.manage_guild:
        rows = db.execute("SELECT ign, clazz FROM members ORDER BY ign").fetchall()
    else:
        rows = db.execute(
            "SELECT ign, clazz FROM members WHERE discord_id = ? ORDER BY power DESC", (interaction.user.id,)
        ).fetchall()
    key = fold(current)
    return [
        app_commands.Choice(name=f"{sect_plain_tag(r['clazz'])} {r['ign']}"[:100], value=r["ign"][:100])
        for r in rows
        if not key or key in fold(r["ign"])
    ][:25]


@bot.tree.command(
    name="bang_chaomung",
    description="(Admin) Đăng bảng Chào mừng & Tự động cấp Role Thành viên bang / Bạn bè tới chơi",
)
@app_commands.describe(
    ten_bang="Tên bang hội hiển thị trên bảng (VD: Huyết Long Pan)",
    role_thanh_vien="Role sẽ tự động cấp khi chọn đúng tên nhân vật trong bang",
    role_ban_be="Role sẽ tự động cấp khi bấm nút hoặc thả reaction 🥷 Bạn bè tới chơi",
    kenh_duyet="Kênh nhận thông báo khi có người mới chưa có tên trong CSV xin vào bang",
    doi_biet_danh="Tự động đổi biệt danh Discord của thành viên theo tên nhân vật trong game",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def bang_chaomung(
    interaction: discord.Interaction,
    ten_bang: str = "Huyết Long Pan",
    role_thanh_vien: discord.Role = None,
    role_ban_be: discord.Role = None,
    kenh_duyet: discord.TextChannel = None,
    doi_biet_danh: bool = True,
):
    set_setting("guild_bang_name", ten_bang.strip())
    if role_thanh_vien:
        set_setting("member_role_id", str(role_thanh_vien.id))
    if role_ban_be:
        set_setting("guest_role_id", str(role_ban_be.id))
    if kenh_duyet:
        set_setting("approve_channel_id", str(kenh_duyet.id))
    set_setting("auto_nickname", "1" if doi_biet_danh else "0")

    await interaction.response.send_message(view=WelcomeGuildLayout(ten_bang.strip()))
    msg = await interaction.original_response()
    set_setting("welcome_message_id", str(msg.id))
    try:
        await msg.add_reaction("🥷")
    except discord.HTTPException:
        pass
