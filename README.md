# ⚡ Terix Ryze Telegram Bot

A Telegram automation bot for the Ryze (Banglalink) digital ecosystem - multi-user OTP login,
automatic daily coin claims, a coin store for data packs, and an admin control hub.

**Made by Terix** · https://t.me/terix_bd · https://t.me/internetfor_al

## Features

- **OTP login** with a Ryze number (multi-user, multi-SIM, keeps sessions alive)
- **Web Management Dashboard** (`webui.py`) - live balance & active packs (`/api/v1/balance`), SIM fleet & OTP login, Coin & Main Balance pack purchases, usage/transaction history, coupons, refer-and-earn, and fleet admin controls
- **Automatic daily claims** at 12:05 BST (configurable) with a fleet report to the admin
- **Coin Store** - exchange coins for 100MB / 1GB / 2GB / 5GB data packs
- **Admin hub** - pause/resume, broadcast, SIM limit, auto-claim time, claim-all, telemetry, DB export
- **MongoDB** storage (`users`, `sim_accounts`, `bot_settings`, `access_whitelist`, `expired_session_alerts`, `daily_claim_records`)

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy the token.
2. Configure the environment:

```bash
export BOT_TOKEN="123456:ABC..."
export ADMIN_ID="123456789"                                    # your Telegram numeric ID
export MONGODB_URI="mongodb+srv://user:pass@cluster.mongodb.net"
export MONGODB_DB="ryze_bot"                                   # optional, defaults to ryze_bot
export GAMIZE_API_KEY="..."                                    # key for the Gamize rewards API
export WEB_ADMIN_USER="admin"                                  # web dashboard username
export WEB_ADMIN_PASSWORD="change-this-strong-password"        # web dashboard password
export FLASK_SECRET_KEY="random-hex-secret"                    # optional, recommended for production
export PORT="10000"                                            # web server port
```

3. Install and run:

```bash
pip install -r requirements.txt
python3 bot.py          # runs Telegram bot + Web Management UI together
# OR run the Web Management UI standalone:
python3 webui.py
```

Docker: `docker build -t terix-ryze-bot . && docker run -e BOT_TOKEN=... -e MONGODB_URI=... terix-ryze-bot`

## Notes

- `/start` is the only command; everything else is menu buttons.
- Use responsibly and only with accounts you own or are authorized to manage.
