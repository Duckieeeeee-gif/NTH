import discord

from nth.client import make_close_button
from nth.config import fit, progress_bar, rank_badge
from nth.db import db
from nth.sects import get_sect, sect_badge, sect_emoji, sect_inline, sect_plain_tag
from nth.services.discord_cache import ensure_discord_names, get_discord_names, uncached_discord_ids

PAGE_SIZE = 15
SORTS = {
    "power": ("Lực chiến (Cao -> Thấp)", "power", "DESC"),
    "power_asc": ("Lực chiến (Thấp -> Cao)", "power", "ASC"),
    "level": ("Cấp độ (Cao -> Thấp)", "level", "DESC"),
    "ign": ("Tên nhân vật (A -> Z)", "ign", "ASC"),
    "clazz": ("Gom nhóm Môn phái", "clazz", "ASC"),
}


def query_members(sort: str, clazz: str, filter_mode: str):
    _, col, direction = SORTS[sort]
    where = []
    params = []
    if clazz:
        where.append("clazz = ?")
        params.append(clazz)
    if filter_mode == "pending":
        where.append("discord_id IS NULL")
    elif filter_mode == "done":
        where.append("discord_id IS NOT NULL")

    sql = "SELECT * FROM members"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" ORDER BY {col} {direction}, power DESC, ign ASC"
    return db.execute(sql, params).fetchall()


class ListLayout(discord.ui.LayoutView):
    """Bảng danh sách bang hội (Components V2 + ANSI Table + Chế độ xem thẻ)."""

    def __init__(self, owner_id: int, filter_mode: str = "all", sort: str = "power", style_mode: str = "ansi"):
        super().__init__(timeout=300)
        self.owner_id = owner_id
        self.filter_mode = filter_mode  # "all" | "pending" | "done"
        self.sort = sort
        self.clazz = None
        self.style_mode = style_mode    # "ansi" | "discord" | "card"
        self.page = 0
        self.pages = 1
        self.message = None
        self.build_ui()

    def build_ui(self):
        self.clear_items()
        rows = query_members(self.sort, self.clazz, self.filter_mode)
        self.pages = max(1, -(-len(rows) // PAGE_SIZE))
        self.page = max(0, min(self.page, self.pages - 1))
        chunk = rows[self.page * PAGE_SIZE : (self.page + 1) * PAGE_SIZE]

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

        sect_counts = {}
        for r in rows:
            sect_counts[r["clazz"]] = sect_counts.get(r["clazz"], 0) + 1
        sect_summary = "  ".join(
            f"{sect_inline(k)} `{v}`"
            for k, v in sorted(sect_counts.items(), key=lambda x: -x[1])[:7]
        )

        title_map = {
            "all": "Danh Sách Thành Viên Bang",
            "pending": "Thành Viên Chưa Báo Danh",
            "done": "Thành Viên Đã Báo Danh",
        }
        title = title_map[self.filter_mode]
        if self.clazz:
            title += f" · Phái {self.clazz}"

        accent = get_sect(self.clazz).color if self.clazz else (0xE67E22 if self.filter_mode == "pending" else 0x5865F2)

        box = discord.ui.Container(accent_colour=discord.Colour(accent))
        header_text = (
            f"## {title}\n"
            f"**Tiến độ báo danh:** **{done}/{total}** {progress_bar(done, total, 10)}\n"
            f"**Lực chiến TB:** `{avg_power:,}` · **Đang lọc:** `{len(rows)}` thành viên"
        )
        if sect_summary:
            header_text += f"\n{sect_summary}"

        next_view = {
            "ansi": ("Xem Username & ID", discord.ButtonStyle.primary),
            "discord": ("Xem Thẻ Chi Tiết", discord.ButtonStyle.secondary),
            "card": ("Xem Bảng ANSI", discord.ButtonStyle.secondary),
        }
        nb_label, nb_style = next_view.get(self.style_mode, next_view["ansi"])
        btn_toggle_style = discord.ui.Button(label=nb_label, style=nb_style)
        btn_toggle_style.callback = self.on_toggle_style
        box.add_item(discord.ui.Section(discord.ui.TextDisplay(header_text), accessory=btn_toggle_style))
        box.add_item(discord.ui.Separator())

        names = get_discord_names([r["discord_id"] for r in chunk if r["discord_id"]])

        if not chunk:
            body = "*Không có thành viên nào trong danh mục này.*"
        elif self.style_mode == "discord":
            R = "\u001b[0m"
            BOLD = "\u001b[1;37m"
            GRAY = "\u001b[0;30m"
            GREEN = "\u001b[1;32m"
            GOLD = "\u001b[1;33m"
            CYAN = "\u001b[1;36m"
            WHITE = "\u001b[0;37m"

            header = f"{BOLD}{'#':>2}   {'Tên Nhân Vật':<13} {'Username Discord':<17} {'ID Discord':<19}{R}"
            sep = f"{GRAY}{'─' * 56}{R}"
            lines = [header, sep]
            for i, r in enumerate(chunk, start=self.page * PAGE_SIZE + 1):
                dot = f"{GREEN}+{R}" if r["discord_id"] else f"{GRAY}-{R}"
                rk_col = GOLD if i <= 3 else WHITE
                if r["discord_id"]:
                    uname = (names.get(r["discord_id"]) or ("", ""))[0]
                    uname_txt = f"@{uname}" if uname else "(không tra được)"
                    id_txt = str(r["discord_id"])
                else:
                    uname_txt, id_txt = "— chưa báo danh", "—"
                lines.append(
                    f"{rk_col}{i:>2}{R} {dot} {BOLD}{fit(r['ign'], 13):<13}{R} "
                    f"{CYAN}{fit(uname_txt, 17):<17}{R} {WHITE}{id_txt:<19}{R}"
                )
            body = (
                "-# Username & ID Discord đã liên kết với từng nhân vật *(bôi đen ID để copy · bảng rộng, trên điện thoại có thể kéo ngang)*\n"
                "```ansi\n" + "\n".join(lines) + "\n```"
            )
        elif self.style_mode == "card":
            lines = []
            for i, r in enumerate(chunk, start=self.page * PAGE_SIZE + 1):
                if r["discord_id"]:
                    uname = (names.get(r["discord_id"]) or ("", ""))[0]
                    who = f"<@{r['discord_id']}>" + (f" `@{uname}`" if uname else "")
                else:
                    who = "`Chưa báo danh`"
                ntk = f" · NTK `{r['ntk_partner']}`" if r["ntk_partner"] else ""
                lines.append(
                    f"{rank_badge(i)} {sect_badge(r['clazz'])} **{r['ign']}** · LC **{r['power']:,}**{ntk} — {who}"
                )
            body = "\n".join(lines)
        else:
            R = "\u001b[0m"
            BOLD = "\u001b[1;37m"
            GRAY = "\u001b[0;30m"
            GREEN = "\u001b[1;32m"
            GOLD = "\u001b[1;33m"
            CYAN = "\u001b[1;36m"

            header = f"{BOLD}{'#':>2}   {'Tên Nhân Vật':<15} {'Môn Phái':<10} {'Lực Chiến':>9}{R}"
            sep = f"{GRAY}{'─' * 43}{R}"
            lines = [header, sep]
            for i, r in enumerate(chunk, start=self.page * PAGE_SIZE + 1):
                dot = f"{GREEN}+{R}" if r["discord_id"] else f"{GRAY}-{R}"
                rk_col = GOLD if i <= 3 else "\u001b[0;37m"
                sect_ansi = get_sect(r["clazz"]).ansi
                pwr_str = f"{r['power']:,}"
                lines.append(
                    f"{rk_col}{i:>2}{R} {dot} {BOLD}{fit(r['ign'], 15):<15}{R} "
                    f"{sect_ansi}{fit(r['clazz'], 10):<10}{R} {CYAN}{pwr_str:>9}{R}"
                )
            body = (
                "-# `+` Đã báo danh   `-` Chưa báo danh   *(Bấm nút ở góc phải để xem username & ID Discord hoặc thẻ chi tiết)*\n"
                "```ansi\n" + "\n".join(lines) + "\n```"
            )

        box.add_item(discord.ui.TextDisplay(body))
        box.add_item(discord.ui.Separator())

        nav_row = discord.ui.ActionRow()
        sec = discord.ButtonStyle.secondary

        btn_first = discord.ui.Button(label="<<", style=sec, disabled=(self.page == 0))
        btn_prev = discord.ui.Button(label="<", style=sec, disabled=(self.page == 0))
        btn_page = discord.ui.Button(
            label=f"Trang {self.page + 1}/{self.pages}",
            style=discord.ButtonStyle.primary,
            disabled=True,
        )
        btn_next = discord.ui.Button(label=">", style=sec, disabled=(self.page >= self.pages - 1))

        filter_labels = {
            "all": ("Lọc: Tất cả", discord.ButtonStyle.secondary),
            "pending": ("Lọc: Chưa báo danh", discord.ButtonStyle.danger),
            "done": ("Lọc: Đã báo danh", discord.ButtonStyle.success),
        }
        f_label, f_style = filter_labels[self.filter_mode]
        btn_filter = discord.ui.Button(label=f_label, style=f_style)

        btn_first.callback = self.go_first
        btn_prev.callback = self.go_prev
        btn_next.callback = self.go_next
        btn_filter.callback = self.cycle_filter

        for b in (btn_first, btn_prev, btn_page, btn_next, btn_filter):
            nav_row.add_item(b)
        box.add_item(nav_row)

        sort_row = discord.ui.ActionRow()
        self.sort_select = discord.ui.Select(
            placeholder="Sắp xếp theo...",
            options=[
                discord.SelectOption(label=v[0], value=k, default=(k == self.sort))
                for k, v in SORTS.items()
            ],
        )
        self.sort_select.callback = self.on_sort
        sort_row.add_item(self.sort_select)
        box.add_item(sort_row)

        class_row = discord.ui.ActionRow()
        classes = [r[0] for r in db.execute("SELECT DISTINCT clazz FROM members ORDER BY clazz")]
        class_opts = [
            discord.SelectOption(label="Tất cả môn phái", value="__all__", default=(self.clazz is None))
        ]
        for c in classes[:24]:
            s = get_sect(c)
            class_opts.append(
                discord.SelectOption(
                    label=f"{sect_plain_tag(c)} {c} ({s.role})"[:100],
                    value=c,
                    emoji=sect_emoji(c),
                    default=(c == self.clazz),
                )
            )
        self.class_select = discord.ui.Select(placeholder="Lọc theo môn phái...", options=class_opts)
        self.class_select.callback = self.on_class
        class_row.add_item(self.class_select)
        box.add_item(class_row)

        close_row = discord.ui.ActionRow()
        close_row.add_item(make_close_button(self))
        box.add_item(close_row)

        box.add_item(
            discord.ui.TextDisplay(
                f"-# Hiển thị {len(chunk)}/{len(rows)} thành viên · {SORTS[self.sort][0]}"
            )
        )
        self.add_item(box)

    def page_discord_ids(self):
        rows = query_members(self.sort, self.clazz, self.filter_mode)
        pages = max(1, -(-len(rows) // PAGE_SIZE))
        page = max(0, min(self.page, pages - 1))
        chunk = rows[page * PAGE_SIZE : (page + 1) * PAGE_SIZE]
        return [r["discord_id"] for r in chunk if r["discord_id"]]

    async def refresh(self, interaction: discord.Interaction):
        missing = []
        if self.style_mode in ("discord", "card"):
            missing = uncached_discord_ids(self.page_discord_ids())
        if missing:
            await interaction.response.defer()
            await ensure_discord_names(missing)
            self.build_ui()
            await interaction.edit_original_response(view=self)
        else:
            self.build_ui()
            await interaction.response.edit_message(view=self)

    async def go_first(self, interaction: discord.Interaction):
        self.page = 0
        await self.refresh(interaction)

    async def go_prev(self, interaction: discord.Interaction):
        self.page -= 1
        await self.refresh(interaction)

    async def go_next(self, interaction: discord.Interaction):
        self.page += 1
        await self.refresh(interaction)

    async def cycle_filter(self, interaction: discord.Interaction):
        order = ["all", "pending", "done"]
        self.filter_mode = order[(order.index(self.filter_mode) + 1) % len(order)]
        self.page = 0
        await self.refresh(interaction)

    async def on_toggle_style(self, interaction: discord.Interaction):
        order = ["ansi", "discord", "card"]
        self.style_mode = order[(order.index(self.style_mode) + 1) % len(order)]
        await self.refresh(interaction)

    async def on_sort(self, interaction: discord.Interaction):
        self.sort = self.sort_select.values[0]
        self.page = 0
        await self.refresh(interaction)

    async def on_class(self, interaction: discord.Interaction):
        v = self.class_select.values[0]
        self.clazz = None if v == "__all__" else v
        self.page = 0
        await self.refresh(interaction)

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Bảng này do người khác mở. Bạn hãy gõ `/danhsach` để tự xem và lọc.",
                ephemeral=True,
            )
            return False
        return True
