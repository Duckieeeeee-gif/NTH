import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv

load_dotenv()
load_dotenv(".ENV")

TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = os.getenv("GUILD_ID")

VN = timezone(timedelta(hours=7))
BRAND_FOOTER = "-# Nghịch Thủy Hàn · Bang hội"

# Cấu trúc: Tên chuẩn -> (Viết tắt, Vai trò, Màu Hex, Mã màu ANSI)
SECT_INFO = {
    "Thiết Y":     ("TY", "Chống chịu", 0xE67E22, "\u001b[1;33m"),
    "Tố Vấn":      ("TV", "Trị liệu",   0xFF6B81, "\u001b[1;32m"),
    "Huyết Hà":    ("HH", "Sát thương", 0xE74C3C, "\u001b[1;31m"),
    "Thần Tương":  ("TT", "Sát thương", 0x3498DB, "\u001b[1;34m"),
    "Toái Mộng":   ("TM", "Sát thương", 0x1ABC9C, "\u001b[1;36m"),
    "Cửu Linh":    ("CL", "Sát thương", 0x9B59B6, "\u001b[1;35m"),
    "Long Ngâm":   ("LN", "Sát thương", 0xF1C40F, "\u001b[1;33m"),
    "Huyền Cơ":    ("HC", "Sát thương", 0x95A5A6, "\u001b[1;37m"),
    "Triều Quang": ("TQ", "Trị liệu",   0x00CEC9, "\u001b[1;36m"),
    "Thương Lan":  ("TL", "Chống chịu", 0xD35400, "\u001b[1;33m"),
}
DEFAULT_SECT = ("?", "Khác", 0x5865F2, "\u001b[0;37m")

log = logging.getLogger("nthbot")
if not log.handlers:
    _fh = RotatingFileHandler("bot.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    log.addHandler(_fh)
    log.setLevel(logging.INFO)


def fold(text: str) -> str:
    """Bỏ dấu tiếng Việt và chuyển chữ thường để tìm kiếm."""
    text = unicodedata.normalize("NFD", str(text).replace("đ", "d").replace("Đ", "D"))
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return " ".join(text.lower().split())


SECT_ALIASES = {}
for _canonical, (_short, *_rest) in SECT_INFO.items():
    SECT_ALIASES[fold(_canonical)] = _canonical
    SECT_ALIASES[_short.lower()] = _canonical


def normalize_sect(raw_name: str) -> str:
    """Chuẩn hóa tên môn phái (VD: 'to van', 'TV' -> 'Tố Vấn')."""
    cleaned = " ".join(str(raw_name or "").split())
    if not cleaned:
        return "?"
    return SECT_ALIASES.get(fold(cleaned), cleaned)


def get_sect(name: str) -> tuple[str, str, int, str]:
    return SECT_INFO.get(normalize_sect(name), DEFAULT_SECT)


def short_class(name: str) -> str:
    norm = normalize_sect(name)
    if norm in SECT_INFO:
        return SECT_INFO[norm][0]
    return "".join(p[0] for p in norm.split()).upper() or "?"


def progress_bar(cur: int, total: int, size: int = 12) -> str:
    filled = min(size, round(cur / total * size)) if total > 0 else 0
    pct = round(cur / total * 100) if total > 0 else 0
    bar = "▰" * filled + "░" * (size - filled)
    return f"`{bar}` **{pct}%**"


def rank_badge(idx: int) -> str:
    return f"`#{idx:>2}`"


def now() -> str:
    return datetime.now(VN).strftime("%d/%m/%Y %H:%M")


def to_int(text, default: int = 0) -> int:
    digits = re.sub(r"\D", "", str(text or ""))
    return int(digits) if digits else default


def fit(text: str, width: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[: width - 1] + "…"
