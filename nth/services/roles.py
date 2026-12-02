import json
import re

import discord

from nth.client import get_main_guild
from nth.config import SECT_INFO, fold, get_sect, normalize_sect, now
from nth.db import db, get_setting, set_setting


def get_sect_role_map() -> dict:
    try:
        data = json.loads(get_setting("sect_roles", "{}") or "{}")
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def sect_roles_enabled() -> bool:
    return get_setting("sect_roles_enabled", "0") == "1"


def _role_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(text))


def sect_of_role_name(name: str):
    """Nhận diện tên role môn phái (vd 'Huyết Hà', 'HH', 'huyet ha'). Không khớp -> None."""
    key = _role_key(name)
    if not key:
        return None
    for sect, (short, *_rest) in SECT_INFO.items():
        if key == _role_key(sect) or key == short.lower():
            return sect
    return None


async def ensure_sect_roles(guild: discord.Guild) -> tuple[list, list, list]:
    """Tạo role cho mọi môn phái còn thiếu (dùng lại role trùng tên nếu đã có). Trả về (mới tạo, đã có, lỗi)."""
    mapping = get_sect_role_map()
    created, existing, failed = [], [], []
    for sect, (_short, _role, color, _ansi) in SECT_INFO.items():
        role = guild.get_role(int(mapping[sect])) if mapping.get(sect) else None
        if not role:
            same = [r for r in guild.roles if not r.managed and sect_of_role_name(r.name) == sect]
            role = discord.utils.get(same, name=sect) or (same[0] if same else None)
        if role:
            existing.append(sect)
        else:
            try:
                role = await guild.create_role(
                    name=sect,
                    colour=discord.Colour(color),
                    mentionable=True,
                    reason="Tạo role môn phái tự động",
                )
                created.append(sect)
            except discord.HTTPException:
                failed.append(sect)
                continue
        mapping[sect] = str(role.id)
    set_setting("sect_roles", json.dumps(mapping, ensure_ascii=False))
    set_setting("sect_roles_enabled", "1")
    return created, existing, failed


def main_sect_of(user_id: int):
    row = db.execute(
        "SELECT clazz FROM members WHERE discord_id = ? ORDER BY power DESC LIMIT 1", (user_id,)
    ).fetchone()
    return normalize_sect(row["clazz"]) if row else None


async def sync_sect_role(guild: discord.Guild, user_id: int) -> str:
    """Gắn đúng 1 role môn phái theo nhân vật chính (lực chiến cao nhất), gỡ các role phái khác.
    Trả về: 'ok', 'same', 'skip', 'fail'."""
    if not guild or not sect_roles_enabled():
        return "skip"
    mapping = get_sect_role_map()
    sect_roles = {sect: guild.get_role(int(rid)) for sect, rid in mapping.items() if rid}
    sect_roles = {s: r for s, r in sect_roles.items() if r}
    if not sect_roles:
        return "skip"
    try:
        member = guild.get_member(user_id) or await guild.fetch_member(user_id)
    except discord.HTTPException:
        return "skip"

    want = sect_roles.get(main_sect_of(user_id))
    managed_ids = {r.id for r in sect_roles.values()}
    to_remove = [
        r for r in member.roles
        if r != want and not r.managed and (r.id in managed_ids or sect_of_role_name(r.name))
    ]
    to_add = [want] if want and want not in member.roles else []
    if not to_remove and not to_add:
        return "same"
    try:
        if to_remove:
            await member.remove_roles(*to_remove, reason="Đổi môn phái")
        if to_add:
            await member.add_roles(*to_add, reason="Đồng bộ role môn phái")
        return "ok"
    except discord.HTTPException:
        return "fail"


async def sync_all_sect_roles(guild: discord.Guild) -> dict:
    result = {"ok": 0, "same": 0, "skip": 0, "fail": 0}
    if not guild or not sect_roles_enabled():
        return result
    ids = [r[0] for r in db.execute("SELECT DISTINCT discord_id FROM members WHERE discord_id IS NOT NULL")]
    for uid in ids:
        result[await sync_sect_role(guild, uid)] += 1
    return result


def sect_options(current: str = None) -> list:
    return [
        discord.SelectOption(
            label=sect,
            value=sect,
            description=f"{short} · {role}",
            default=(sect == normalize_sect(current or "")),
        )
        for sect, (short, role, _color, _ansi) in SECT_INFO.items()
    ][:25]


async def apply_sect_change(interaction: discord.Interaction, ign: str, new_sect: str) -> str:
    row = db.execute("SELECT * FROM members WHERE ign = ?", (ign,)).fetchone()
    if not row:
        return "Nhân vật không còn tồn tại."
    if row["discord_id"] != interaction.user.id and not interaction.permissions.manage_guild:
        return "Bạn chỉ đổi được môn phái của nhân vật của chính mình."
    old = normalize_sect(row["clazz"])
    db.execute("UPDATE members SET clazz = ?, updated_at = ? WHERE ign = ?", (new_sect, now(), row["ign"]))
    db.commit()
    _short, role_name, _color, _ansi = get_sect(new_sect)
    msg = f"**{row['ign']}**: `{old}` -> **{new_sect}** (*{role_name}*)"
    if row["discord_id"]:
        res = await sync_sect_role(interaction.guild or get_main_guild(), row["discord_id"])
        if res == "ok":
            msg += "\nĐã đổi role môn phái trên Discord."
        elif res == "fail":
            msg += "\nChưa đổi được role: hãy kéo role của Bot lên cao hơn các role môn phái."
    msg += "\n-# Lần nhập danh sách bang tiếp theo sẽ lấy môn phái theo file trong game."
    return msg


class SectPickerView(discord.ui.LayoutView):
    def __init__(self, ign: str, current: str):
        super().__init__(timeout=300)
        self.ign = ign
        box = discord.ui.Container(accent_colour=discord.Colour(get_sect(current)[2]))
        box.add_item(
            discord.ui.TextDisplay(
                f"## Đổi Môn Phái\n**{ign}** đang là `{normalize_sect(current)}`.\n"
                "Chọn môn phái mới bên dưới, bot sẽ tự đổi role môn phái cho bạn."
            )
        )
        sel = discord.ui.Select(placeholder="Chọn môn phái mới...", options=sect_options(current))

        async def on_pick(interaction: discord.Interaction):
            from nth.ui.profile import ProfileLayout

            await interaction.response.defer()
            msg = await apply_sect_change(interaction, self.ign, sel.values[0])
            fresh = db.execute("SELECT * FROM members WHERE ign = ?", (self.ign,)).fetchone()
            if fresh:
                await interaction.edit_original_response(
                    view=ProfileLayout(fresh, header_title="Đã Đổi Môn Phái", extra_notes=[msg])
                )
            else:
                await interaction.followup.send(msg, ephemeral=True)

        sel.callback = on_pick
        row = discord.ui.ActionRow()
        row.add_item(sel)
        box.add_item(row)
        self.add_item(box)


async def grant_member_role_and_nick(guild: discord.Guild, user_id: int, ign: str = None) -> list[str]:
    """Tự động cấp Role Thành Viên Bang (và gỡ Role Khách nếu có) khi báo danh thành công."""
    notes = []
    if not guild:
        return notes
    member = guild.get_member(user_id)
    if not member:
        try:
            member = await guild.fetch_member(user_id)
        except discord.HTTPException:
            return notes

    member_role_id = get_setting("member_role_id", "")
    guest_role_id = get_setting("guest_role_id", "")

    if member_role_id:
        role = guild.get_role(int(member_role_id))
        if role and role not in member.roles:
            try:
                await member.add_roles(role, reason=f"Báo danh nhân vật bang: {ign}")
                notes.append(f"Đã cấp role <@&{role.id}>")
            except discord.HTTPException:
                notes.append(f"Chưa cấp được role <@&{role.id}> (Hãy kéo Role của Bot lên cao hơn)")

    if guest_role_id:
        g_role = guild.get_role(int(guest_role_id))
        if g_role and g_role in member.roles:
            try:
                await member.remove_roles(g_role, reason="Đã trở thành thành viên chính thức của bang")
            except discord.HTTPException:
                pass

    if ign and get_setting("auto_nickname", "1") == "1":
        try:
            if member.display_name != ign:
                await member.edit(nick=ign[:32], reason="Đồng bộ tên nhân vật trong bang")
                notes.append(f"Đã đổi biệt danh thành **{ign}**")
        except discord.HTTPException:
            pass

    if await sync_sect_role(guild, user_id) == "ok":
        notes.append(f"Đã gắn role môn phái **{main_sect_of(user_id)}**")

    return notes
