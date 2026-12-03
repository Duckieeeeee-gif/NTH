from app.client import bot
from app.config import TOKEN
from app.features import (  # noqa: F401 - đăng ký lệnh và sự kiện lên bot
    automation,
    events,
    lifecycle,
    lottery,
    maintenance,
    members,
    system,
)


def main():
    if not TOKEN:
        raise RuntimeError("Thiếu biến môi trường DISCORD_TOKEN!")
    bot.run(TOKEN)


if __name__ == "__main__":
    main()