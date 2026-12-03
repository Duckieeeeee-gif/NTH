from dataclasses import dataclass

from app.config import fold


@dataclass(frozen=True)
class Sect:
    """Định nghĩa chuẩn cho từng môn phái.

    Để thay chữ viết tắt sang icon phái sau này, chỉ cần điền `icon`
    (VD: icon="<:cuulinh:123456789012345678>") ngay tại danh sách SECTS bên dưới.
    """

    name: str
    code: str
    role: str
    color: int
    ansi: str
    icon: str = ""
    aliases: tuple[str, ...] = ()


SECTS: tuple[Sect, ...] = (
    Sect("Thiết Y",     "TY", "Chống chịu", 0xE67E22, "\u001b[1;33m", icon="<:TY:1557047906966577232>"),
    Sect("Tố Vấn",      "TV", "Trị liệu",   0xFF6B81, "\u001b[1;32m", icon="<:TV:1557048964505665679>"),
    Sect("Huyết Hà",    "HH", "Sát thương", 0xE74C3C, "\u001b[1;31m", icon="<:HH:1557048790219886783>"),
    Sect("Thần Tương",  "TT", "Sát thương", 0x3498DB, "\u001b[1;34m", icon="<:TT:1557047555953664000>"),
    Sect("Toái Mộng",   "TM", "Sát thương", 0x1ABC9C, "\u001b[1;36m", icon="<:TM:1557048863305769001>"),
    Sect("Cửu Linh",    "9L", "Sát thương", 0x9B59B6, "\u001b[1;35m", icon="<:CL:1557047679924703345>", aliases=("cl",)),
    Sect("Long Ngâm",   "LN", "Sát thương", 0xF1C40F, "\u001b[1;33m", icon="<:LN:1557048153214287995>"),
    Sect("Huyền Cơ",    "HC", "Sát thương", 0x95A5A6, "\u001b[1;37m"),
)

DEFAULT_SECT = Sect("?", "?", "Khác", 0x5865F2, "\u001b[0;37m")
SECT_MAP: dict[str, Sect] = {s.name: s for s in SECTS}

SECT_ALIASES: dict[str, str] = {}
for _s in SECTS:
    SECT_ALIASES[fold(_s.name)] = _s.name
    SECT_ALIASES[_s.code.lower()] = _s.name
    for _alias in _s.aliases:
        SECT_ALIASES[fold(_alias)] = _s.name


def normalize_sect(raw_name: str) -> str:
    """Chuẩn hóa tên môn phái (VD: 'to van', 'TV', '9L', 'CL' -> tên chuẩn)."""
    cleaned = " ".join(str(raw_name or "").split())
    if not cleaned:
        return "?"
    return SECT_ALIASES.get(fold(cleaned), cleaned)


def get_sect(name: str) -> Sect:
    return SECT_MAP.get(normalize_sect(name), DEFAULT_SECT)


def short_class(name: str) -> str:
    norm = normalize_sect(name)
    if norm in SECT_MAP:
        return SECT_MAP[norm].code
    return "".join(p[0] for p in norm.split()).upper() or "?"


def sect_badge(name: str) -> str:
    """Nhãn hiển thị trong Markdown/Embed: ưu tiên icon phái nếu đã cấu hình, không thì `[code]`."""
    s = get_sect(name)
    if s.icon:
        return s.icon
    return f"`[{short_class(name)}]`"


def sect_inline(name: str) -> str:
    """Nhãn gọn cho dòng thống kê phái (icon nếu có, không thì **code**)."""
    s = get_sect(name)
    if s.icon:
        return s.icon
    return f"**{short_class(name)}**"


def sect_plain_tag(name: str) -> str:
    """Nhãn dạng text thuần cho SelectOption / Autocomplete."""
    return f"[{short_class(name)}]"


def sect_emoji(name: str):
    """Trả về emoji/custom emoji cho SelectOption nếu phái đã cấu hình icon."""
    s = get_sect(name)
    return s.icon or None


def sect_matches_query(clazz: str, folded_key: str) -> bool:
    """Kiểm tra từ khóa (đã fold) có khớp tên phái, mã viết tắt (VD: 9L) hoặc alias không."""
    if not folded_key:
        return True
    if folded_key in fold(clazz):
        return True
    s = get_sect(clazz)
    if folded_key == s.code.lower():
        return True
    return any(folded_key == fold(a) for a in s.aliases)
