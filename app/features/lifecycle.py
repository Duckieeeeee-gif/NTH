import asyncio
import re

import discord

import app.db as db_mod
from app.client import bot, get_main_guild, send_friendly_error, simple_layout
from app.config import log
from app.db import db, get_setting
from app.features.automation import send_monday_weekly_report
from app.features.events import EventLayout, handle_click, refresh_message
from app.services.csv_import import auto_demote_left_members, build_import_result_layout, process_csv_import
from app.services.roles import sync_all_sect_roles


@bot.event
async def on_ready():
    print(f"[BOT] Đã đăng nhập thành công: {bot.user}")
    log.info("Bot online: %s", bot.user)
    try:
        await bot.change_presence(
            status=discord.Status.online,
            activity=discord.Game(name="Bang Chiến · /huongdan"),
        )
    except discord.HTTPException:
        pass
    if db_mod.SYNCED_ON_BOOT:
        db_mod.SYNCED_ON_BOOT = False
        for ev in db.execute("SELECT * FROM events WHERE closed = 0 AND message_id IS NOT NULL").fetchall():
            await refresh_message(ev)


@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    """Cấp Role 'Bạn bè tới chơi' khi người dùng thả reaction 🥷 bên dưới bảng chào mừng."""
    if payload.user_id == bot.user.id or not payload.guild_id:
        return
    welcome_msg_id = get_setting("welcome_message_id", "")
    if not welcome_msg_id or str(payload.message_id) != welcome_msg_id:
        return
    if str(payload.emoji) != "🥷":
        return

    guest_role_id = get_setting("guest_role_id", "")
    if not guest_role_id:
        return
    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return
    role = guild.get_role(int(guest_role_id))
    member = payload.member or guild.get_member(payload.user_id)
    if role and member and role not in member.roles:
        try:
            await member.add_roles(role, reason="Thả reaction 🥷 Bạn bè tới chơi")
        except discord.HTTPException:
            pass


@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    """Gỡ Role 'Bạn bè tới chơi' khi người dùng bỏ reaction 🥷."""
    if payload.user_id == bot.user.id or not payload.guild_id:
        return
    welcome_msg_id = get_setting("welcome_message_id", "")
    if not welcome_msg_id or str(payload.message_id) != welcome_msg_id:
        return
    if str(payload.emoji) != "🥷":
        return

    guest_role_id = get_setting("guest_role_id", "")
    if not guest_role_id:
        return
    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return
    role = guild.get_role(int(guest_role_id))
    member = guild.get_member(payload.user_id)
    if not member:
        try:
            member = await guild.fetch_member(payload.user_id)
        except discord.HTTPException:
            return
    if role and member and role in member.roles:
        try:
            await member.remove_roles(role, reason="Bỏ reaction 🥷 Bạn bè tới chơi")
        except discord.HTTPException:
            pass


@bot.event
async def on_message(message: discord.Message):
    """Cho phép Admin kéo thả trực tiếp file .csv vào tin nhắn riêng (DM) với Bot."""
    if message.author.bot or message.guild is not None:
        return

    csv_attachments = [att for att in message.attachments if att.filename.lower().endswith(".csv")]
    if not csv_attachments:
        return

    admin_id_str = get_setting("admin_id", "")
    is_authorized = bool(admin_id_str and str(message.author.id) == admin_id_str)
    if not is_authorized:
        for g in bot.guilds:
            member = g.get_member(message.author.id)
            if member and member.guild_permissions.manage_guild:
                is_authorized = True
                break

    if not is_authorized:
        await message.channel.send("Bạn không có quyền Quản trị viên để cập nhật danh sách bang qua DM.")
        return

    att = csv_attachments[0]
    if att.size > 1_000_000:
        await message.channel.send("File CSV quá lớn (tối đa 1MB).")
        return

    raw = (await att.read()).decode("utf-8-sig", errors="replace")
    diff = process_csv_import(raw, xoa_nguoi_da_roi=True)
    await sync_all_sect_roles(get_main_guild())
    diff["auto_note"] = await auto_demote_left_members(get_main_guild())

    view = build_import_result_layout(diff, title="## Đã Nhận File CSV Tuần Mới Qua DM")
    btn_publish_now = discord.ui.Button(label="Đăng Báo Cáo Đầu Tuần Ngay", style=discord.ButtonStyle.primary)

    async def on_publish_now(inter: discord.Interaction):
        await inter.response.defer(ephemeral=True)
        ok, info = await send_monday_weekly_report(force_create_event=True)
        prefix = "[OK]" if ok else "[Lỗi]"
        await inter.followup.send(f"{prefix} {info}", ephemeral=True)

    btn_publish_now.callback = on_publish_now
    action_row = discord.ui.ActionRow()
    action_row.add_item(btn_publish_now)
    view.children[0].add_item(discord.ui.Separator())
    view.children[0].add_item(action_row)

    await message.channel.send(view=view)


@bot.event
async def on_interaction(interaction: discord.Interaction):
    """Xử lý dự phòng khi nút không có trong ViewStore (tạo ở máy khác / hết hạn / lệch message_id)."""
    if interaction.type != discord.InteractionType.component:
        return
    cid = (interaction.data or {}).get("custom_id", "")
    m_req = re.fullmatch(r"req_(ok|no):(\d+):(\d+)", cid)
    if m_req:
        from app.ui.picker import handle_approval_action

        action, req_id, guild_id = m_req.group(1), int(m_req.group(2)), int(m_req.group(3))
        await asyncio.sleep(0.5)
        if not interaction.response.is_done():
            try:
                await handle_approval_action(interaction, req_id, guild_id, approve=(action == "ok"))
            except Exception as e:
                await send_friendly_error(interaction, cid, e)
        return

    m = re.fullmatch(r"ev:(\d+):(\w+)", cid)
    if m:
        eid, key = int(m.group(1)), m.group(2)
        ev = db.execute("SELECT * FROM events WHERE id = ?", (eid,)).fetchone()
        if not ev:
            try:
                await interaction.response.send_message(
                    view=simple_layout(
                        "## Bảng này không còn dữ liệu\n"
                        f"Bot không tìm thấy **Sự kiện #{eid}** trong dữ liệu hiện tại "
                        "(có thể bảng được tạo khi bot chạy ở máy khác, hoặc đã bị xóa).\n"
                        "-# Nhờ Quản trị viên đăng bảng mới bằng `/sukien` hoặc `/danglai_sukien`.",
                        0x95A5A6,
                        timeout=60,
                    ),
                    ephemeral=True,
                )
            except discord.HTTPException:
                pass
            return

        await asyncio.sleep(0.5)
        if not interaction.response.is_done():
            try:
                bot.add_view(EventLayout(eid, disabled=bool(ev["closed"])))
                await handle_click(interaction, eid, key)
            except Exception as e:
                await send_friendly_error(interaction, f"ev:{eid}:{key}", e)
        return

    await asyncio.sleep(2.0)
    if not interaction.response.is_done():
        try:
            await interaction.response.send_message(
                "Bảng thao tác này đã hết hạn hoặc được tạo ở phiên bot khác. Bạn gõ lại lệnh để mở bảng mới nhé.",
                ephemeral=True,
            )
        except discord.HTTPException:
            pass
