# Ryze Web Manager

A responsive web management console for the Ryze (Banglalink) digital ecosystem — live balance & active packs, multi-SIM OTP login, automatic daily coin claims, coin & balance package store, usage insights, coupons, and MongoDB fleet management.

## Features

- **Live Balance & Quotas** (`/api/v1/balance`, `/api/v1/me`) — main balance, loan, internet/minute/SMS quotas, radial donut gauge, and active pack breakdown
- **Multi-SIM OTP Fleet** — connect/re-login Ryze numbers via OTP, switch SIMs, refresh tokens, and proactive 2-hour rolling session keep-alive
- **Automatic Daily Claims** — scheduled daily coin, streak & spin-wheel claims at 12:05 BST (configurable) plus 1-tap Fleet Claim-All
- **Offers & Store** — Coin Exchange store (`100MB / 1GB / 2GB / 5GB` + loyalty offers) and full Balance pack catalog
- **Insights & Rewards** — usage charts and history (`internet`, `calls`, `sms`, `recharges`, `loyalty-points`), coupons, subscriptions, and refer-and-earn
- **Light & Dark Mode** — responsive Mobile + Desktop UI with instant theme switching

## Setup

1. Configure environment variables (or `.env`):

```bash
export MONGODB_URI="mongodb+srv://user:pass@cluster.mongodb.net"
export MONGODB_DB="ryze_bot"                                   # optional, defaults to ryze_bot
export GAMIZE_API_KEY="..."                                    # key for the Gamize rewards API
export WEB_ADMIN_USER="admin"                                  # web dashboard username
export WEB_ADMIN_PASSWORD="change-this-strong-password"        # web dashboard password
export FLASK_SECRET_KEY="random-hex-secret"                    # recommended for production
export PORT="10000"                                            # web server port
```

2. Install and run:

```bash
pip install -r requirements.txt
python3 webui.py
# or with Gunicorn (1 worker so background schedulers run once):
gunicorn -w 1 --threads 8 -b 0.0.0.0:10000 "webui:create_app(start_daemons=True)"
```

Docker: `docker build -t ryze-web-manager . && docker run -e MONGODB_URI=... -e WEB_ADMIN_PASSWORD=... ryze-web-manager`
