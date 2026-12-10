import discord

from app.client import bot, make_close_button
from app.config import BRAND_FOOTER

HELP_SECTIONS = [
    ("member", "Thành viên", 0x2ECC71, [
        ("nhanvat", "Xem & sửa nhân vật của bạn (tên ingame, môn phái)"),
        ("doiphai", "Đổi môn phái, bot tự đổi role phái"),
        ("tracuu", "Xem thẻ hồ sơ nhân vật và Nhất Tuyến Khiên"),
        ("danhsach", "Danh sách bang: lọc phái, sắp xếp, xem Discord"),
        ("lich_su_quay", "Lịch sử quay thẻ tháng"),
    ]),
    ("war", "Bang Chiến", 0xE74C3C, [
        ("sukien", "Đăng bảng điểm danh (Tham gia · Dự bị · Vắng · PVP/PVE)"),
        ("danglai_sukien", "Đăng lại bảng Bang Chiến mới nhưng vẫn giữ nguyên người đã đăng ký"),
        ("huysukien", "Xóa một bảng Bang Chiến"),
        ("quay_thuong", "Quay thẻ tháng sau trận thắng"),
    ]),
    ("admin", "Quản lý bang", 0x3498DB, [
        ("nhap", "Nhập file CSV danh sách bang (tự phát hiện người mới / rời bang)"),
        ("xuat_csv", "Xuất danh sách bang ra CSV"),
        ("gan_nhanvat", "Gán nhân vật cho một tài khoản Discord"),
        ("xoa", "Xóa một nhân vật khỏi danh sách"),
        ("xu_ly_roi_bang", "Hạ quyền người đã rời bang (role Kẻ lạ mặt)"),
        ("tao_role_phai", "Tạo & đồng bộ role môn phái (tự gắn icon nếu server đủ boost)"),
        ("icon_role_phai", "Gắn icon cho role môn phái"),
        ("tu_dong_ha_quyen", "Bật/tắt tự hạ quyền người rời bang khi nhập danh sách"),
        ("bang_chaomung", "Đăng bảng chào mừng nhận role"),
    ]),
    ("system", "Hệ thống", 0x9B59B6, [
        ("baotri", "Thông báo bảo trì có thanh tiến độ"),
        ("baotri_quanly", "Gia hạn / hoàn tất / hủy bảo trì"),
        ("cauhinh_tudong", "Cài DM xin file Chủ Nhật & báo cáo Thứ 2"),
        ("test_tudong", "Chạy thử các tính năng tự động"),
        ("saoluu", "Tải bản sao lưu dữ liệu bot"),
        ("phuchoi_db", "Nạp lại dữ liệu từ players.db hoặc file sao lưu .db"),
    ]),
]
ADMIN_SECTIONS = {"war", "admin", "system"}


class HelpLayout(discord.ui.LayoutView):
    def __init__(self, is_admin: bool, section: str = "member"):
        super().__init__(timeout=300)
        self.is_admin = is_admin
        self.section = section
        self.build()

    def build(self):
        self.clear_items()
        cmd_ids = {c.name: c.id for c in getattr(bot.tree, "_synced_cache", [])}
        sections = [s for s in HELP_SECTIONS if self.is_admin or s[0] not in ADMIN_SECTIONS]
        key, title, color, items = next((s for s in sections if s[0] == self.section), sections[0])

        box = discord.ui.Container(accent_colour=discord.Colour(color))
        box.add_item(discord.ui.TextDisplay(f"## Hướng Dẫn Bot Bang Hội\n### {title}"))
        lines = []
        for name, desc in items:
            cid = cmd_ids.get(name)
            mention = f"</{name}:{cid}>" if cid else f"`/{name}`"
            lines.append(f"{mention}\n-# {desc}")
        box.add_item(discord.ui.TextDisplay("\n".join(lines)))
        if key == "member":
            box.add_item(discord.ui.Separator())
            box.add_item(
                discord.ui.TextDisplay(
                    "**Mẹo:** trên bảng Bang Chiến, bấm **Tham gia**, **Dự bị** hoặc **Báo vắng** là xong. "
                    "Lần đầu chưa có tên trong hệ thống, bot sẽ tự mở khung nhập thông tin gửi Quản lý duyệt."
                )
            )

        row = discord.ui.ActionRow()
        if len(sections) > 1:
            for k, label, _c, _i in sections:
                b = discord.ui.Button(
                    label=label,
                    style=discord.ButtonStyle.primary if k == key else discord.ButtonStyle.secondary,
                )
                b.callback = self._go(k)
                row.add_item(b)
        row.add_item(make_close_button(self))
        box.add_item(row)
        box.add_item(discord.ui.TextDisplay(BRAND_FOOTER + " · Bấm vào tên lệnh để dùng ngay"))
        self.add_item(box)

    def _go(self, k):
        async def cb(interaction: discord.Interaction):
            self.section = k
            self.build()
            await interaction.response.edit_message(view=self)
        return cb
