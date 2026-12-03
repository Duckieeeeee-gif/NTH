import time

import discord
from discord import app_commands

from app.config import GUILD_ID, log
from app.db import db, get_setting


def simple_layout(
    text: str, color: int = 0x95A5A6, timeout: int = 300, closable: bool = False
) -> discord.ui.LayoutView:
    box = discord.ui.Container(accent_colour=discord.Colour(color))
    box.add_item(discord.ui.TextDisplay(text))
    view = discord.ui.LayoutView(timeout=timeout)
    if closable:
        row = discord.ui.ActionRow()
        row.add_item(make_close_button(view))
        box.add_item(row)
    view.add_item(box)
    return view


async def close_ephemeral(interaction: discord.Interaction, view: discord.ui.LayoutView = None):
    """Đóng tin nhắn ẩn (xóa nếu Discord hỗ trợ, không thì thu gọn thành thông báo ngắn)."""
    if view is not None:
        view.stop()
    await interaction.response.defer(thinking=False)
    try:
        await interaction.delete_original_response()
    except discord.HTTPException:
        await interaction.edit_original_response(view=simple_layout("Đã đóng.", 0x95A5A6, timeout=30))


def make_close_button(view: discord.ui.LayoutView = None, label: str = "Đóng") -> discord.ui.Button:
    btn = discord.ui.Button(label=label, style=discord.ButtonStyle.danger)

    async def _on_close(interaction: discord.Interaction):
        await close_ephemeral(interaction, view)

    btn.callback = _on_close
    return btn


class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        from app.features.events import EventLayout, event_ticker
        from app.features.maintenance import maintenance_ticker
        from app.ui.welcome import WelcomeGuildLayout

        if GUILD_ID:
            guild = discord.Object(id=int(GUILD_ID))
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            self.tree.clear_commands(guild=None)
            await self.tree.sync()
        else:
            synced = await self.tree.sync()
        self.tree._synced_cache = synced
        print(f"[BOT] Đã đồng bộ {len(synced)} lệnh lên Discord: " + ", ".join(sorted(c.name for c in synced)))

        self.add_view(WelcomeGuildLayout())

        rows = db.execute(
            "SELECT id, message_id, closed FROM events WHERE message_id IS NOT NULL AND start_ts >= ?",
            (int(time.time()) - 60 * 86400,),
        ).fetchall()
        for r in rows:
            self.add_view(EventLayout(r["id"], disabled=bool(r["closed"])))

        if not event_ticker.is_running():
            event_ticker.start()
        if not maintenance_ticker.is_running():
            maintenance_ticker.start()


bot = Bot()


def get_main_guild():
    if GUILD_ID:
        g = bot.get_guild(int(GUILD_ID))
        if g:
            return g
    return bot.guilds[0] if len(bot.guilds) == 1 else None


def resolve_guild(interaction: discord.Interaction):
    if interaction.guild:
        return interaction.guild
    return get_main_guild()


async def is_guild_admin(guild: discord.Guild, user_id: int) -> bool:
    if get_setting("admin_id", "") == str(user_id):
        return True
    try:
        m = guild.get_member(user_id) or await guild.fetch_member(user_id)
    except discord.HTTPException:
        return False
    return m.guild_permissions.manage_guild


async def send_friendly_error(interaction: discord.Interaction, where: str, error: Exception):
    """Ghi lỗi vào bot.log và báo cho người bấm thông báo dễ hiểu."""
    log.error("Lỗi ở %s (user %s): %r", where, getattr(interaction.user, "id", "?"), error, exc_info=error)
    view = simple_layout(
        "## Có lỗi nhỏ xảy ra\n"
        "Bot chưa xử lý được thao tác này. Bạn thử lại sau ít phút nhé.\n"
        "-# Nếu lỗi lặp lại, báo Quản trị viên kèm thời điểm bấm (lỗi đã được ghi vào nhật ký bot).",
        0xE67E22,
        timeout=60,
    )
    try:
        if interaction.response.is_done():
            await interaction.followup.send(view=view, ephemeral=True)
        else:
            await interaction.response.send_message(view=view, ephemeral=True)
    except discord.HTTPException:
        pass


@bot.tree.error
async def _on_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "Lệnh này chỉ dành cho Quản trị viên."
    elif isinstance(error, app_commands.NoPrivateMessage):
        msg = "Lệnh này chỉ dùng được trong server, không dùng trong tin nhắn riêng."
    elif isinstance(error, app_commands.CommandOnCooldown):
        msg = f"Bạn thao tác hơi nhanh, thử lại sau {error.retry_after:.0f} giây nhé."
    else:
        await send_friendly_error(interaction, f"/{getattr(interaction.command, 'name', '?')}", getattr(error, "original", error))
        return
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except discord.HTTPException:
        pass


async def _view_on_error(self, interaction: discord.Interaction, error: Exception, item):
    await send_friendly_error(interaction, f"{type(self).__name__}/{getattr(item, 'custom_id', '?')}", error)


async def _modal_on_error(self, interaction: discord.Interaction, error: Exception):
    await send_friendly_error(interaction, type(self).__name__, error)


for _cls in (getattr(discord.ui, "View", None), getattr(discord.ui, "LayoutView", None)):
    if _cls is not None:
        _cls.on_error = _view_on_error
discord.ui.Modal.on_error = _modal_on_error
