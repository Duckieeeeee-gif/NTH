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
