import csv
import io
import json
import time
from datetime import datetime

import discord
from discord import app_commands

from nth.client import bot, make_close_button
from nth.config import VN, progress_bar, rank_badge
from nth.db import db, get_setting, set_setting
from nth.features.events import EventLayout, next_saturday_20h


async def send_sunday_dm_prompt() -> tuple[bool, str]:
    admin_id_str = get_setting("admin_id", "")
    if not admin_id_str:
        return False, "Chưa cấu hình Admin nhận DM. Hãy dùng lệnh `/cauhinh_tudong` trước."

    try:
        user = bot.get_user(int(admin_id_str)) or await bot.fetch_user(int(admin_id_str))
    except discord.HTTPException:
        return False, f"Không thể tìm thấy tài khoản Admin ID `{admin_id_str}`."

    stats = db.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN discord_id IS NOT NULL THEN 1 ELSE 0 END) AS done
        FROM members
        """
    ).fetchone()
    total = int(stats["total"] or 0)
    done = int(stats["done"] or 0)

    box = discord.ui.Container(accent_colour=discord.Colour(0xF1C40F))
    box.add_item(
        discord.ui.TextDisplay(
            "## Chủ Nhật Rồi — Nhắc Gửi File Danh Sách Bang\n"
            f"Chào Quản trị viên <@{user.id}>, đã đến giờ chốt sổ quân số cuối tuần để chuẩn bị cho **Sáng Thứ 2**."
        )
    )
    box.add_item(discord.ui.Separator())
    box.add_item(
        discord.ui.TextDisplay(
            f"**Quân số hiện tại trong Bot:** `{total}` thành viên (`{done}/{total}` đã báo danh Discord)\n\n"
            "### Cách gửi danh sách mới:\n"
            "- Kéo thả trực tiếp file `.csv` danh sách bang vào khung chat DM này.\n"
            "- Bot sẽ tự động:\n"
            "  • Thêm thành viên mới vào bang & cập nhật lực chiến.\n"
            "  • Lọc và xóa những người đã rời bang.\n"
            "  • Chuẩn bị **Báo cáo quân số đầu tuần** + **Mở bảng điểm danh Bang Chiến Thứ 7** vào sáng Thứ 2."
        )
    )

    btn_export = discord.ui.Button(
        label="Tải File CSV Hiện Tại Để Đối Chiếu",
        style=discord.ButtonStyle.secondary,
    )

    async def on_export_dm(inter: discord.Interaction):
        rows = db.execute("SELECT * FROM members ORDER BY power DESC, ign ASC").fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["ten", "luc_chien", "mon_phai", "cap_do"])
        for r in rows:
            writer.writerow([r["ign"], r["power"], r["clazz"], r["level"]])
        data = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
        await inter.response.send_message(
            content="File CSV quân số hiện tại trong bot:",
            file=discord.File(data, filename="danh_sach_hien_tai.csv"),
            ephemeral=True,
        )

    btn_export.callback = on_export_dm
    row_act = discord.ui.ActionRow()
    row_act.add_item(btn_export)
    box.add_item(discord.ui.Separator())
    box.add_item(row_act)

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(box)

    try:
        await user.send(view=view)
        return True, f"Đã gửi tin nhắn DM đòi file CSV tới <@{user.id}>."
    except discord.Forbidden:
        return False, "Không thể gửi DM cho bạn (Hãy bật cho phép nhận tin nhắn từ thành viên cùng Server)."


async def send_monday_weekly_report(force_create_event: bool = False) -> tuple[bool, str]:
    chan_id_str = get_setting("announce_channel_id", "")
    if not chan_id_str:
        return False, "Chưa cài đặt kênh thông báo Thứ 2. Hãy chạy `/cauhinh_tudong` trước."

    try:
        channel = bot.get_channel(int(chan_id_str)) or await bot.fetch_channel(int(chan_id_str))
    except discord.HTTPException:
        return False, f"Không tìm thấy kênh thông báo ID `{chan_id_str}`."

    stats = db.execute(
        """
        SELECT COUNT(*) AS total,
               SUM(CASE WHEN discord_id IS NOT NULL THEN 1 ELSE 0 END) AS done,
               AVG(power) AS avg_power
        FROM members
        """
    ).fetchone()
    total = int(stats["total"] or 0)
    done = int(stats["done"] or 0)
    avg_power = int(stats["avg_power"] or 0)

    top3 = db.execute("SELECT ign, clazz, power FROM members ORDER BY power DESC LIMIT 3").fetchall()
    unlinked = db.execute(
        "SELECT ign, clazz FROM members WHERE discord_id IS NULL ORDER BY power DESC"
    ).fetchall()

    raw_diff = get_setting("latest_csv_diff", "")
    diff = json.loads(raw_diff) if raw_diff else None

    now_vn = datetime.now(VN)
    box = discord.ui.Container(accent_colour=discord.Colour(0x3498DB))
    box.add_item(
        discord.ui.TextDisplay(
            f"## Điểm Danh Quân Số Đầu Tuần ({now_vn.strftime('%d/%m/%Y')})\n"
            "Chúc toàn thể huynh đệ bang hội một tuần mới bứt phá lực chiến và sẵn sàng cho **Bang Chiến Thứ 7**."
        )
    )
    box.add_item(discord.ui.Separator())

    overview = (
        f"**Quân số hiện tại:** **{total}** thành viên\n"
        f"**Đã liên kết Discord:** **{done}/{total}** {progress_bar(done, total, 10)}\n"
        f"**Lực chiến trung bình:** `{avg_power:,}`"
    )
    if top3:
        top_str = "  ·  ".join(
            f"{rank_badge(i)} **{r['ign']}** (`{r['power']:,}`)"
            for i, r in enumerate(top3, start=1)
        )
        overview += f"\n**Top Lực Chiến:** {top_str}"
    box.add_item(discord.ui.TextDisplay(overview))

    if diff and (int(time.time()) - diff.get("sync_ts", 0) <= 3 * 86400):
        box.add_item(discord.ui.Separator())
        added_txt = ", ".join(diff["added"][:15]) if diff["added"] else "*Không có*"
        removed_txt = ", ".join(diff["removed"][:15]) if diff["removed"] else "*Không có*"
        box.add_item(
            discord.ui.TextDisplay(
                f"### Biến Động Nhân Sự Tuần Này *(Cập nhật: {diff['sync_time']})*\n"
                f"**Thành viên mới ({len(diff['added'])}):** {added_txt}\n"
                f"**Đã rời bang ({len(diff['removed'])}):** {removed_txt}"
            )
        )

    if unlinked:
        box.add_item(discord.ui.Separator())
        unlinked_names = ", ".join(f"**{r['ign']}**" for r in unlinked[:20])
        more_ul = f" … (+{len(unlinked) - 20} người)" if len(unlinked) > 20 else ""
        box.add_item(
            discord.ui.TextDisplay(
                f"**Còn {len(unlinked)} thành viên chưa báo danh Discord:**\n"
                f"{unlinked_names}{more_ul}\n"
                "-# Hãy bấm nút **Báo danh** ngay trên bảng Bang Chiến bên dưới để chọn nhân vật."
            )
        )

    report_view = discord.ui.LayoutView(timeout=None)
    report_view.add_item(box)
    await channel.send(view=report_view)

    auto_ev = get_setting("auto_create_event", "1") == "1" or force_create_event
    created_ev_info = ""
    if auto_ev:
        sat_dt = next_saturday_20h()
        sat_ts = int(sat_dt.timestamp())
        existing = db.execute(
            "SELECT id FROM events WHERE closed = 0 AND ABS(start_ts - ?) < 86400",
            (sat_ts,),
        ).fetchone()
        if not existing:
            ev_title = f"Bang Chiến Thứ 7 ({sat_dt.strftime('%d/%m')})"
            cur = db.execute(
                "INSERT INTO events (title, start_ts, duration, capacity) VALUES (?, ?, 60, 60)",
                (ev_title, sat_ts),
            )
            db.commit()
            eid = cur.lastrowid
            ev_msg = await channel.send(view=EventLayout(eid))
            db.execute(
                "UPDATE events SET channel_id = ?, message_id = ? WHERE id = ?",
                (channel.id, ev_msg.id, eid),
            )
            db.commit()
            bot.add_view(EventLayout(eid))
            created_ev_info = f" & Tự động mở bảng **{ev_title} (#{eid})**"

    return True, f"Đã đăng Báo cáo quân số đầu tuần lên <#{channel.id}>{created_ev_info}."


@bot.tree.command(
    name="cauhinh_tudong",
    description="(Admin) Cài đặt tự động DM đòi file tối Chủ Nhật & Đăng báo cáo sáng Thứ 2",
)
@app_commands.describe(
    kenh_thong_bao="Kênh sẽ tự động đăng báo cáo quân số & bảng Bang Chiến vào sáng Thứ 2",
    admin_nhan_dm="Người sẽ được Bot nhắn tin DM đòi file CSV vào tối Chủ Nhật (Mặc định: Bạn)",
    gio_dm_chu_nhat="Giờ Bot nhắn DM tối Chủ Nhật theo giờ VN (Mặc định: 21:00)",
    gio_bao_cao_thu_2="Giờ Bot đăng thông báo sáng Thứ 2 theo giờ VN (Mặc định: 08:00)",
    tu_mo_bang_chien="Tự động mở luôn bảng tích dấu Bang Chiến Thứ 7 vào sáng Thứ 2",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def cauhinh_tudong(
    interaction: discord.Interaction,
    kenh_thong_bao: discord.TextChannel,
    admin_nhan_dm: discord.Member = None,
    gio_dm_chu_nhat: str = "21:00",
    gio_bao_cao_thu_2: str = "08:00",
    tu_mo_bang_chien: bool = True,
):
    target_admin = admin_nhan_dm or interaction.user
    try:
        datetime.strptime(gio_dm_chu_nhat.strip(), "%H:%M")
        datetime.strptime(gio_bao_cao_thu_2.strip(), "%H:%M")
    except ValueError:
        await interaction.response.send_message(
            "Định dạng giờ không hợp lệ. Hãy nhập kiểu `HH:MM` (VD: `21:00` hoặc `08:00`).",
            ephemeral=True,
        )
        return

    set_setting("announce_channel_id", str(kenh_thong_bao.id))
    set_setting("admin_id", str(target_admin.id))
    set_setting("dm_hour_sun", gio_dm_chu_nhat.strip())
    set_setting("report_hour_mon", gio_bao_cao_thu_2.strip())
    set_setting("auto_create_event", "1" if tu_mo_bang_chien else "0")

    view = discord.ui.LayoutView(timeout=180)
    box = discord.ui.Container(accent_colour=discord.Colour(0x2ECC71))
    box.add_item(discord.ui.TextDisplay("## Đã Lưu Cấu Hình Tự Động Hàng Tuần"))
    box.add_item(discord.ui.Separator())
    box.add_item(
        discord.ui.TextDisplay(
            f"**Admin nhận DM đòi file CSV:** <@{target_admin.id}>\n"
            f"**Giờ DM tối Chủ Nhật:** `{gio_dm_chu_nhat.strip()}` hàng tuần\n"
            f"**Kênh đăng báo cáo sáng Thứ 2:** <#{kenh_thong_bao.id}>\n"
            f"**Giờ đăng báo cáo sáng Thứ 2:** `{gio_bao_cao_thu_2.strip()}` hàng tuần\n"
            f"**Tự động mở Bang Chiến Thứ 7:** `{'Bật' if tu_mo_bang_chien else 'Tắt'}`\n\n"
            "-# Mẹo: Bạn có thể gõ `/test_tudong` để thử nghiệm ngay việc Bot nhắn DM hoặc đăng báo cáo."
        )
    )
    close_row = discord.ui.ActionRow()
    close_row.add_item(make_close_button(view))
    box.add_item(close_row)
    view.add_item(box)
    await interaction.response.send_message(view=view, ephemeral=True)


@bot.tree.command(
    name="test_tudong",
    description="(Admin) Chạy thử ngay tính năng Bot DM đòi file CSV hoặc Đăng báo cáo Thứ 2",
)
@app_commands.describe(che_do="Chọn tính năng bạn muốn chạy thử ngay lập tức")
@app_commands.choices(
    che_do=[
        app_commands.Choice(name="Thử Bot nhắn DM đòi file CSV (Giống tối Chủ Nhật)", value="dm"),
        app_commands.Choice(name="Thử đăng Báo cáo Quân số & Mở Bang Chiến (Giống sáng Thứ 2)", value="report"),
    ]
)
@app_commands.default_permissions(manage_guild=True)
async def test_tudong(interaction: discord.Interaction, che_do: app_commands.Choice[str]):
    await interaction.response.defer(ephemeral=True)
    if che_do.value == "dm":
        if not get_setting("admin_id"):
            set_setting("admin_id", str(interaction.user.id))
        ok, msg = await send_sunday_dm_prompt()
    else:
        if not get_setting("announce_channel_id") and interaction.channel:
            set_setting("announce_channel_id", str(interaction.channel.id))
        ok, msg = await send_monday_weekly_report(force_create_event=True)

    prefix = "[OK]" if ok else "[Lỗi]"
    await interaction.followup.send(f"{prefix} {msg}", ephemeral=True)
