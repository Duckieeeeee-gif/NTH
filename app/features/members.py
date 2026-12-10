import csv
import io
import os
import sqlite3
from datetime import datetime

import discord
from discord import app_commands

from app.client import bot, make_close_button, simple_layout
from app.config import VN, fold, now
from app.db import db, set_setting
from app.sects import SECTS, sect_badge, sect_matches_query, sect_plain_tag
from app.services.csv_import import (
    auto_demote_left_members,
    build_import_result_layout,
    effective_pending,
    process_csv_import,
)
from app.services.roles import (
    apply_sect_change,
    ensure_sect_roles,
    get_sect_role_map,
    grant_member_role_and_nick,
    sync_all_sect_roles,
)
from app.ui.demote import DemoteLayout
from app.ui.member_list import ListLayout
from app.ui.profile import ProfileLayout
from app.ui.welcome import WelcomeGuildLayout


def member_choices(current: str, only_free: bool = False, owner_id: int = None):
    key = fold(current)
    rows = db.execute("SELECT * FROM members ORDER BY ign ASC").fetchall()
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
    status_txt = "Đã liên kết" if r["discord_id"] else "Chưa liên kết"
    return f"{sect_plain_tag(r['clazz'])} {r['ign']} ({status_txt})"[:100]


@bot.tree.command(name="tracuu", description="Xem thẻ hồ sơ của thành viên trong bang")
@app_commands.describe(ten="Gõ tên nhân vật hoặc môn phái cần tra cứu")
async def tracuu(interaction: discord.Interaction, ten: str):
    key = fold(ten)
    all_rows = db.execute("SELECT * FROM members ORDER BY ign ASC").fetchall()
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
        who = f"<@{r['discord_id']}>" if r["discord_id"] else "*Chưa liên kết*"
        ntk = f" · NTK `{r['ntk_partner']}`" if r["ntk_partner"] else ""
        lines.append(f"• {sect_badge(r['clazz'])} **{r['ign']}**{ntk} — {who}")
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


async def show_my_profile(interaction: discord.Interaction, event_id: int = None):
    """Hiện thẻ nhân vật của chính người bấm; chưa có nhân vật thì mở form xin vào bang."""
    me = db.execute(
        "SELECT * FROM members WHERE discord_id = ? ORDER BY ign ASC LIMIT 1", (interaction.user.id,)
    ).fetchone()
    if me:
        await interaction.response.send_message(
            view=ProfileLayout(me, header_title="Hồ Sơ Thành Viên Bang"), ephemeral=True
        )
        return
    from app.ui.picker import RequestJoinModal

    await interaction.response.send_modal(RequestJoinModal(event_id=event_id))


@bot.tree.command(name="nhanvat", description="Xem và sửa thông tin nhân vật của bạn (tên ingame, môn phái)")
@app_commands.guild_only()
async def nhanvat(interaction: discord.Interaction):
    await show_my_profile(interaction)


@bot.tree.command(name="danhsach", description="Xem danh sách bang (Bảng màu ANSI / Thẻ chi tiết, lọc phái)")
async def danhsach(interaction: discord.Interaction):
    if db.execute("SELECT COUNT(*) FROM members").fetchone()[0] == 0:
        await interaction.response.send_message("Danh sách bang đang trống.", ephemeral=True)
        return
    view = ListLayout(interaction.user.id, filter_mode="all")
    await interaction.response.send_message(view=view, ephemeral=True)
    view.message = await interaction.original_response()


@bot.tree.command(name="nhap", description="(Admin) Nhập hoặc cập nhật danh sách bang từ file CSV")
@app_commands.describe(
    file="CSV: ten, mon_phai, ngay_vao_bang (số ngày trong bang, để tự nhận người đổi tên)",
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
    diff["auto_note"] = await auto_demote_left_members(interaction.guild)
    view = build_import_result_layout(diff, closable=True)
    await interaction.followup.send(view=view, ephemeral=True)


@bot.tree.command(name="xuat_csv", description="(Admin) Xuất danh sách thành viên bang hiện tại ra file CSV")
@app_commands.default_permissions(manage_guild=True)
async def xuat_csv(interaction: discord.Interaction):
    rows = db.execute("SELECT * FROM members ORDER BY ign ASC").fetchall()
    if not rows:
        await interaction.response.send_message("Danh sách bang đang trống.", ephemeral=True)
        return

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ten", "mon_phai", "discord_id", "nhat_tuyen_khien", "cap_nhat"])
    for r in rows:
        writer.writerow([
            r["ign"], r["clazz"],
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
    icon_done = []
    if "ROLE_ICONS" in interaction.guild.features:
        for s in SECTS:
            role = interaction.guild.get_role(int(mapping[s.name])) if mapping.get(s.name) else None
            data = bundled_sect_icon(s.name)
            if role and data and not role.display_icon:
                if (await apply_sect_icon(interaction.guild, s.name, data)).startswith("Đã gắn"):
                    icon_done.append(s.name)
    lines = ["## Role Môn Phái"]
    lines.append(" ".join(f"<@&{mapping[s.name]}>" for s in SECTS if mapping.get(s.name)))
    if created:
        lines.append(f"**Tạo mới:** {', '.join(created)}")
    if existing:
        lines.append(f"**Dùng role có sẵn:** {', '.join(existing)}")
    if failed:
        lines.append(f"**Không tạo được:** {', '.join(failed)} (Bot cần quyền *Manage Roles*)")
    if icon_done:
        lines.append(f"**Đã gắn icon:** {', '.join(icon_done)}")
    lines.append(
        f"**Đồng bộ thành viên:** đổi role `{res['ok']}` · đã đúng `{res['same']}` · "
        f"lỗi `{res['fail']}` · không còn trong server `{res['skip']}`"
    )
    if res["fail"]:
        lines.append("-# Lỗi gắn role: vào Server Settings -> Roles, kéo role của Bot lên **trên** các role môn phái.")
    lines.append("-# Từ giờ bot tự đổi role khi thành viên đổi phái, được duyệt vào bang, hoặc khi bạn nhập danh sách mới.")
    await interaction.followup.send(view=simple_layout("\n".join(lines), 0x9B59B6, closable=True), ephemeral=True)


@bot.tree.command(name="doiphai", description="Đổi môn phái nhân vật của bạn (bot tự đổi role môn phái)")
@app_commands.describe(mon_phai="Môn phái mới", nhan_vat="Nhân vật cần đổi (bỏ trống = nhân vật của bạn)")
@app_commands.choices(mon_phai=[app_commands.Choice(name=f"[{s.code}] {s.name}", value=s.name) for s in SECTS][:25])
@app_commands.guild_only()
async def doiphai(interaction: discord.Interaction, mon_phai: app_commands.Choice[str], nhan_vat: str = None):
    if nhan_vat:
        row = db.execute("SELECT * FROM members WHERE ign = ?", (" ".join(nhan_vat.split()),)).fetchone()
    else:
        row = db.execute(
            "SELECT * FROM members WHERE discord_id = ? ORDER BY ign ASC LIMIT 1", (interaction.user.id,)
        ).fetchone()
    if not row:
        await interaction.response.send_message(
            "Tài khoản của bạn chưa có nhân vật trong danh sách bang.", ephemeral=True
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
            "SELECT ign, clazz FROM members WHERE discord_id = ? ORDER BY ign ASC", (interaction.user.id,)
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


# =====================================================
#   TỰ ĐỘNG HẠ QUYỀN · ICON ROLE MÔN PHÁI
# =====================================================
@bot.tree.command(name="tu_dong_ha_quyen", description="(Admin) Bật/tắt tự động hạ quyền người rời bang khi nhập danh sách")
@app_commands.describe(bat="Bật = nhập danh sách xong bot tự gỡ role bang & cấp Kẻ lạ mặt cho người rời bang")
@app_commands.default_permissions(manage_guild=True)
async def tu_dong_ha_quyen(interaction: discord.Interaction, bat: bool):
    set_setting("auto_demote", "1" if bat else "0")
    await interaction.response.send_message(
        "Đã **bật** tự động hạ quyền người rời bang." if bat
        else "Đã **tắt**. Người rời bang sẽ chờ bạn xác nhận ở `/xu_ly_roi_bang`.",
        ephemeral=True,
    )


def _icon_file_name(sect_name: str) -> str:
    # 'Huyền Cơ' -> 'HuyenCo' (cùng kiểu tên với assets/emojis)
    return "".join(w.capitalize() for w in fold(sect_name).split())


def bundled_sect_icon(sect_name: str):
    """Ưu tiên assets/role_icons/<Ten>.png, không có thì dùng assets/emojis/<Ten>.png."""
    for folder in ("assets/role_icons", "assets/emojis"):
        path = os.path.join(folder, f"{_icon_file_name(sect_name)}.png")
        if os.path.isfile(path):
            with open(path, "rb") as f:
                return f.read()
    return None


async def apply_sect_icon(guild: discord.Guild, sect_name: str, data: bytes) -> str:
    if "ROLE_ICONS" not in guild.features:
        return "Server chưa đạt **Boost cấp 2** nên Discord chưa cho gắn icon vào role."
    mapping = get_sect_role_map()
    role = guild.get_role(int(mapping[sect_name])) if mapping.get(sect_name) else None
    if not role:
        return f"Chưa có role **{sect_name}**. Chạy `/tao_role_phai` trước."
    if len(data) > 256 * 1024:
        return "Ảnh quá lớn (tối đa 256KB). Hãy dùng ảnh khoảng 128×128."
    try:
        await role.edit(display_icon=data, reason="Cập nhật icon role môn phái")
    except discord.HTTPException as e:
        return f"Discord từ chối icon ({e.text or 'lỗi'}). Kiểm tra quyền *Manage Roles* và vị trí role của Bot."
    return f"Đã gắn icon cho role <@&{role.id}>."


@bot.tree.command(name="icon_role_phai", description="(Admin) Gắn icon cho role môn phái (ảnh đính kèm hoặc ảnh có sẵn của bot)")
@app_commands.describe(mon_phai="Môn phái cần gắn icon", anh="Ảnh PNG/JPG (bỏ trống = dùng ảnh có sẵn trong assets)")
@app_commands.choices(mon_phai=[app_commands.Choice(name=s.name, value=s.name) for s in SECTS][:25])
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def icon_role_phai(
    interaction: discord.Interaction, mon_phai: app_commands.Choice[str], anh: discord.Attachment = None
):
    await interaction.response.defer(ephemeral=True)
    if anh:
        if not (anh.content_type or "").startswith("image/"):
            await interaction.followup.send("File đính kèm không phải ảnh.", ephemeral=True)
            return
        data = await anh.read()
    else:
        data = bundled_sect_icon(mon_phai.value)
        if not data:
            await interaction.followup.send("Bot không có ảnh sẵn cho phái này, hãy đính kèm ảnh vào ô `anh`.", ephemeral=True)
            return
    await interaction.followup.send(await apply_sect_icon(interaction.guild, mon_phai.value, data), ephemeral=True)
