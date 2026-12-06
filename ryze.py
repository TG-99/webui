#!/usr/bin/env python3
"""
=============================================================================
  RYZE (BANGLALINK) TELEGRAM BOT - FOR RENDER 24/7 DEPLOYMENT
  Features:
    • OTP Login & Multi-user Session Management
    • 1-Click Free Emergency Data Claim (Disbursement)
    • Live Balance & Usage Tracker (Data, Voice, SMS)
    • All Packs & Boosters Browser
    • 🪙 Coin Rewards, Daily Check-in & Exchange Coins for MB (100MB, 1GB, 2GB, 5GB)
    • 📺 Toffee Live TV Stream Extractor & M3U Playlist Generator
=============================================================================
"""

import os
import gc
import re
import sys
import signal
import time
import json
import uuid
import math
import logging
import sqlite3
import tempfile
import threading
import html
import http.cookiejar
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from urllib.parse import quote
import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry
from cryptography.fernet import Fernet, InvalidToken
from flask import Flask, jsonify
from werkzeug.serving import make_server
import telebot
from telebot.apihelper import ApiTelegramException
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("ryze_bot")
logging.getLogger("werkzeug").setLevel(logging.WARNING)

# Bangladesh Standard Time (UTC+6)
BST = timezone(timedelta(hours=6))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_BOT_START_TIME = time.time()
_METRICS_LOCK = threading.Lock()
_BOT_METRICS = {
    "last_batch_at": None,
    "last_batch_trigger": None,
    "last_batch_claimed": 0,
    "last_batch_failed": 0,
    "last_token_refresh_at": None,
    "last_token_refresh_ok": 0,
    "last_token_refresh_fail": 0,
}

def _update_metrics(**kwargs):
    with _METRICS_LOCK:
        _BOT_METRICS.update(kwargs)

def _load_env_file(env_path):
    """Load key=value secrets from a local .env file when not already in os.environ."""
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
    except Exception as e:
        print("[!] Failed to load .env:", e)

_load_env_file(os.path.join(BASE_DIR, ".env"))

# ================= CONFIGURATION =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is required (set in .env or systemd EnvironmentFile).")

ADMIN_ID = int(os.environ.get("ADMIN_ID", "0").strip() or "0")
if not ADMIN_ID:
    raise RuntimeError("ADMIN_ID environment variable is required.")

GAMIZE_API_KEY = os.environ.get("GAMIZE_API_KEY", "").strip()
TOKEN_ENCRYPTION_KEY = os.environ.get("TOKEN_ENCRYPTION_KEY", "").strip()
if not TOKEN_ENCRYPTION_KEY:
    raise RuntimeError("TOKEN_ENCRYPTION_KEY environment variable is required for at-rest token encryption.")

_FERNET = Fernet(TOKEN_ENCRYPTION_KEY.encode("utf-8"))
ENC_PREFIX = "enc:v1:"
SENSITIVE_USER_FIELDS = ("access_token", "refresh_token", "otp_token")

PORT = int(os.environ.get("PORT", 10000))
RENDER_EXTERNAL_URL = os.environ.get("RENDER_EXTERNAL_URL", "")

# ================= ENCRYPTION & SECURITY HELPERS =================
def encrypt_secret(value):
    """Encrypts non-empty sensitive tokens at rest using Fernet (AES-128-CBC + HMAC)."""
    if value is None or value == "":
        return value
    s = str(value)
    if s.startswith(ENC_PREFIX):
        return s
    return ENC_PREFIX + _FERNET.encrypt(s.encode("utf-8")).decode("ascii")

def decrypt_secret(value):
    """Decrypts enc:v1: secrets; passes through legacy plaintext during migration."""
    if value is None or value == "":
        return value
    s = str(value)
    if not s.startswith(ENC_PREFIX):
        return s
    try:
        return _FERNET.decrypt(s[len(ENC_PREFIX):].encode("ascii")).decode("utf-8")
    except (InvalidToken, Exception) as e:
        print(f"[!] Token decryption failed: {e}")
        return None

def esc(val):
    """Escapes untrusted text for safe Telegram HTML formatting."""
    return html.escape("" if val is None else str(val))

def _as_dict(val):
    return val if isinstance(val, dict) else {}

def _as_int(val, default=0):
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(float(val))
    except Exception:
        return default

def _as_float(val, default=0.0):
    if val is None or isinstance(val, bool):
        return default
    try:
        return float(val)
    except Exception:
        return default

_BLOCKED_USERS_LOCK = threading.Lock()
_BLOCKED_USERS_CACHE = set()

def _is_telegram_blocked_error(err):
    code = getattr(err, "error_code", None)
    msg = str(err).lower()
    if code == 403:
        return True
    return any(tok in msg for tok in (
        "bot was blocked by the user",
        "user is deactivated",
        "chat not found",
        "bot can't initiate conversation",
    ))

def _extract_retry_after(err):
    try:
        rj = getattr(err, "result_json", None)
        if isinstance(rj, dict):
            sec = rj.get("parameters", {}).get("retry_after")
            if sec:
                return min(int(sec), 60) + 1
    except Exception:
        pass
    m = re.search(r"retry after (\d+)", str(err), re.IGNORECASE)
    if m:
        return min(int(m.group(1)), 60) + 1
    return 3

def mark_user_bot_blocked(user_id):
    global _BACKUP_DIRTY
    uid = int(user_id)
    with _BLOCKED_USERS_LOCK:
        _BLOCKED_USERS_CACHE.add(uid)
    try:
        with get_user_lock(uid):
            with closing(get_db_connection()) as conn:
                with conn:
                    conn.execute("UPDATE users SET bot_blocked = 1, auto_claim = 0 WHERE user_id = ?", (uid,))
                    conn.execute("UPDATE sim_accounts SET auto_claim = 0 WHERE user_id = ?", (uid,))
            load_backup_users()
            with _BACKUP_LOCK:
                if _BACKUP_CACHE is not None and str(uid) in _BACKUP_CACHE:
                    rec = _BACKUP_CACHE[str(uid)]
                    if isinstance(rec, dict):
                        rec["bot_blocked"] = 1
                        rec["auto_claim"] = 0
                        for s in rec.get("sims") or []:
                            if isinstance(s, dict):
                                s["auto_claim"] = 0
                    _BACKUP_DIRTY = True
    except Exception as e:
        logger.warning("Failed marking user %s blocked: %s", uid, e)

def clear_bot_blocked(user_id):
    global _BACKUP_DIRTY
    uid = int(user_id)
    with _BLOCKED_USERS_LOCK:
        if uid not in _BLOCKED_USERS_CACHE:
            return
        _BLOCKED_USERS_CACHE.discard(uid)
    try:
        with get_user_lock(uid):
            with closing(get_db_connection()) as conn:
                with conn:
                    conn.execute("UPDATE users SET bot_blocked = 0 WHERE user_id = ?", (uid,))
            load_backup_users()
            with _BACKUP_LOCK:
                if _BACKUP_CACHE is not None and str(uid) in _BACKUP_CACHE:
                    rec = _BACKUP_CACHE[str(uid)]
                    if isinstance(rec, dict):
                        rec["bot_blocked"] = 0
                    _BACKUP_DIRTY = True
    except Exception as e:
        logger.warning("Failed clearing blocked flag for user %s: %s", uid, e)

def safe_telegram_call(fn, *args, user_id=None, max_retries=2, raise_on_other=True, **kwargs):
    """Calls a TeleBot API method handling 429 Retry-After and 403 bot-blocked gracefully."""
    if fn in (bot.send_message, bot.edit_message_text) and kwargs.get("parse_mode", "HTML") is not None:
        text_idx = 1 if fn == bot.send_message else 0
        if len(args) > text_idx and isinstance(args[text_idx], str):
            args_list = list(args)
            args_list[text_idx] = apply_premium_emojis(args_list[text_idx])
            args = tuple(args_list)
        elif isinstance(kwargs.get("text"), str):
            kwargs = dict(kwargs)
            kwargs["text"] = apply_premium_emojis(kwargs["text"])

    attempt = 0
    while True:
        try:
            return fn(*args, **kwargs)
        except ApiTelegramException as e:
            if getattr(e, "error_code", None) == 429 and attempt < max_retries:
                wait_s = _extract_retry_after(e)
                logger.warning("Telegram 429 rate-limit (uid=%s): sleeping %ss", user_id, wait_s)
                time.sleep(wait_s)
                attempt += 1
                continue
            if _is_telegram_blocked_error(e):
                if user_id is not None:
                    logger.info("User %s blocked bot or deactivated (%s); pausing auto-claim.", user_id, e)
                    mark_user_bot_blocked(user_id)
                return None
            if raise_on_other:
                raise
            logger.warning("Telegram API error (uid=%s): %s", user_id, e)
            return None

REQUIRED_CHANNELS = [
    {
        "chat_id": "@internet_for_all_backup",
        "url": "https://t.me/internet_for_all_backup",
        "title": "𝐈𝐍𝐓𝐄𝐑𝐍𝐄𝐓 𝐅𝐎𝐑 𝐀𝐋𝐋(BACKUP)",
    },
    {
        "chat_id": "@internetfor_al",
        "url": "https://t.me/internetfor_al",
        "title": "𝐈𝐍𝐓𝐄𝐑𝐍𝐄𝐓 𝐅𝐎𝐑 𝐀𝐋𝐋",
    },
    {
        "chat_id": "@terix_bd",
        "url": "https://t.me/terix_bd",
        "title": "TeriX BD",
    },
]
FORCE_SUB_CACHE_TTL = 60
_FORCE_SUB_CACHE = {}
_FORCE_SUB_LOCK = threading.Lock()
_VALID_CHAT_MEMBER_STATUSES = ("member", "administrator", "creator")

REQUIRED_REFERRALS = 5
SUBSCRIPTION_DAYS = 90
SUBSCRIPTION_SECONDS = SUBSCRIPTION_DAYS * 86400
_BOT_USERNAME_CACHE = None
_BOT_USERNAME_LOCK = threading.Lock()

def _get_bot_username():
    """Returns cached Telegram bot username without hitting network in unmocked unit tests."""
    global _BOT_USERNAME_CACHE
    with _BOT_USERNAME_LOCK:
        if _BOT_USERNAME_CACHE:
            return _BOT_USERNAME_CACHE
    env_uname = os.environ.get("BOT_USERNAME", "").strip().lstrip("@")
    if env_uname:
        with _BOT_USERNAME_LOCK:
            _BOT_USERNAME_CACHE = env_uname
        return env_uname
    get_me_fn = getattr(bot, "get_me", None)
    is_mocked = getattr(type(get_me_fn), "__module__", "").startswith("unittest.mock")
    if "TEST_BOT_TOKEN" in str(getattr(bot, "token", "")) and not is_mocked:
        return "ryze_aibot"
    try:
        me = bot.get_me()
        uname = str(getattr(me, "username", "") or "").strip().lstrip("@")
        if uname:
            with _BOT_USERNAME_LOCK:
                _BOT_USERNAME_CACHE = uname
            return uname
    except Exception:
        pass
    return "ryze_aibot"

def is_subscription_active(user, now_ts=None):
    """Returns True if user has an unexpired 30-day pass or Admin login approval."""
    if not user:
        return False
    if _as_int(user.get("user_id"), 0) == ADMIN_ID:
        return True
    if _as_int(user.get("admin_approved"), 0) == 1:
        return True
    now_val = int(now_ts if now_ts is not None else time.time())
    return _as_int(user.get("sub_expires_at"), 0) > now_val

def get_referral_progress(user):
    """Returns (total_refs, cycle_refs, remaining_refs, sub_expires_at)."""
    total = _as_int((user or {}).get("referral_count"), 0)
    consumed = _as_int((user or {}).get("referrals_consumed"), 0)
    cycle = max(0, total - consumed)
    remaining = max(0, REQUIRED_REFERRALS - cycle)
    sub_exp = _as_int((user or {}).get("sub_expires_at"), 0)
    return total, cycle, remaining, sub_exp

def _format_sub_expiry_str(sub_exp, lang="en"):
    if not sub_exp:
        return L(lang, "Inactive", "সক্রিয় নয়")
    dt = datetime.fromtimestamp(int(sub_exp), tz=BST)
    return dt.strftime("%d %b %Y, %I:%M %p")

def _sub_remaining_days(sub_exp, now_ts=None):
    now_val = int(now_ts if now_ts is not None else time.time())
    rem_sec = int(sub_exp or 0) - now_val
    if rem_sec <= 0:
        return 0
    return max(1, math.ceil(rem_sec / 86400))

def _capture_pending_referral(user_id, raw_text, tg_user=None):
    """Records referred_by (or basic unverified profile) BEFORE Force-Sub blocks /start."""
    parts = str(raw_text or "").strip().split()
    ref_id = 0
    if len(parts) >= 2 and parts[1].startswith("ref_"):
        ref_str = parts[1][4:].strip()
        try:
            ref_id = int(ref_str)
        except Exception:
            ref_id = 0

    with get_user_lock(user_id):
        existing = get_user(user_id)
        if not existing:
            save_kwargs = {"referral_verified": 0}
            if ref_id > 0 and ref_id != int(user_id) and get_user(ref_id):
                save_kwargs["referred_by"] = ref_id
            if tg_user is not None:
                save_kwargs["first_name"] = getattr(tg_user, "first_name", None)
                save_kwargs["username"] = getattr(tg_user, "username", None)
            save_user(user_id, _sync_sim=False, **save_kwargs)
            return

        if existing.get("referred_by") or existing.get("referral_verified") or existing.get("access_token"):
            return
        if ref_id <= 0 or ref_id == int(user_id) or not get_user(ref_id):
            return
        save_kwargs = {"referred_by": ref_id, "referral_verified": 0}
        if tg_user is not None:
            save_kwargs["first_name"] = getattr(tg_user, "first_name", None)
            save_kwargs["username"] = getattr(tg_user, "username", None)
        save_user(user_id, _sync_sim=False, **save_kwargs)

def finalize_pending_referral_if_verified(user_id, tg_user=None):
    """Credits the referrer ONLY once the invited user passes channel verification."""
    uid = int(user_id)
    ref_id = 0
    with get_user_lock(uid):
        u = get_user(uid)
        if not u:
            save_kwargs = {"referral_verified": 1}
            if tg_user is not None:
                save_kwargs["first_name"] = getattr(tg_user, "first_name", None)
                save_kwargs["username"] = getattr(tg_user, "username", None)
            save_user(uid, _sync_sim=False, **save_kwargs)
            return False
        if _as_int(u.get("referral_verified"), 0):
            return False
        ref_id = _as_int(u.get("referred_by"), 0)
        save_user(uid, _sync_sim=False, referral_verified=1)
        if not ref_id or ref_id == uid:
            return False

    unlocked_now = False
    new_total = 0
    new_exp = 0
    cycle_refs = 0
    ref_lang = "en"
    ref_logged_in = False
    with get_user_lock(ref_id):
        ref_u = get_user(ref_id)
        if not ref_u:
            return False
        ref_lang = get_user_lang(ref_u)
        ref_logged_in = bool(ref_u.get("access_token"))
        new_total = _as_int(ref_u.get("referral_count"), 0) + 1
        consumed = _as_int(ref_u.get("referrals_consumed"), 0)
        new_exp = _as_int(ref_u.get("sub_expires_at"), 0)
        now_ts = int(time.time())
        while (new_total - consumed) >= REQUIRED_REFERRALS:
            consumed += REQUIRED_REFERRALS
            base_ts = max(now_ts, new_exp)
            new_exp = base_ts + SUBSCRIPTION_SECONDS
            unlocked_now = True
        cycle_refs = max(0, new_total - consumed)
        save_user(
            ref_id,
            _sync_sim=False,
            referral_count=new_total,
            referrals_consumed=consumed,
            sub_expires_at=new_exp,
        )

    friend_name = esc((getattr(tg_user, "first_name", None) if tg_user else None) or L(ref_lang, "Friend", "বন্ধু"))
    if unlocked_now:
        exp_str = _format_sub_expiry_str(new_exp, ref_lang)
        days_bn = to_bn_digits(SUBSCRIPTION_DAYS)
        msg_txt = (
            f"🎉 <b>{L(ref_lang, f'{SUBSCRIPTION_DAYS}-Day Subscription Unlocked!', f'{days_bn} দিনের সাবস্ক্রিপশন আনলক হয়েছে!')}</b>\n\n"
            f"<blockquote>"
            f"👤 <b>{L(ref_lang, 'Latest Friend', 'নতুন বন্ধু')}:</b> <b>{friend_name}</b>\n"
            f"👥 <b>{L(ref_lang, 'Total Verified Referrals', 'মোট ভেরিফাইড রেফার')}:</b> <code>{new_total}</code>\n"
            f"🔓 <b>{L(ref_lang, 'Plan Status', 'প্ল্যান স্ট্যাটাস')}:</b> 🟢 {L(ref_lang, f'Active ({SUBSCRIPTION_DAYS} Days)', f'সক্রিয় ({days_bn} দিন)')}\n"
            f"📅 <b>{L(ref_lang, 'Valid Until', 'মেয়াদ')}:</b> <code>{esc(exp_str)}</code>"
            f"</blockquote>\n\n"
            f"👉 {L(ref_lang, f'Login & Auto-Claim are now unlocked for {SUBSCRIPTION_DAYS} days!', f'এখন আপনার লগইন এবং {days_bn} দিনের অটো-ক্লেইম চালু হয়ে গেছে!')}"
        )
        mk = InlineKeyboardMarkup()
        if not ref_logged_in:
            mk.row(pbtn(L(ref_lang, "🔑 Login Ryze Account", "🔑 Ryze অ্যাকাউন্ট লগইন"), callback_data="start_login", style="success"))
        mk.row(pbtn(L(ref_lang, "👥 Referral Dashboard", "👥 রেফারেল ড্যাশবোর্ড"), callback_data="refer_menu", style="primary"))
        safe_telegram_call(bot.send_message, ref_id, msg_txt, reply_markup=mk, user_id=ref_id, raise_on_other=False)
    else:
        rem = max(0, REQUIRED_REFERRALS - cycle_refs)
        msg_txt = (
            f"🎉 <b>{L(ref_lang, 'New Verified Referral!', 'নতুন ভেরিফাইড রেফারেল যুক্ত হয়েছে!')}</b>\n\n"
            f"<blockquote>"
            f"👤 <b>{L(ref_lang, 'Friend', 'বন্ধু')}:</b> <b>{friend_name}</b>\n"
            f"👥 <b>{L(ref_lang, 'Progress', 'অগ্রগতি')}:</b> <code>{cycle_refs}/{REQUIRED_REFERRALS}</code> "
            f"<i>({L(ref_lang, f'{rem} more needed', f'আরও {to_bn_digits(rem)}টি বাকি')})</i>\n"
            f"📊 <b>{L(ref_lang, 'Total Referrals', 'মোট রেফারেল')}:</b> <code>{new_total}</code>"
            f"</blockquote>"
        )
        safe_telegram_call(bot.send_message, ref_id, msg_txt, user_id=ref_id, raise_on_other=False)
    return True

_PENDING_REF_LOCK = threading.Lock()
_PENDING_REF_CURSOR = 0
_PENDING_REF_USER_NEXT_CHECK = {}
_PENDING_REF_REFERRER_NEXT_CHECK = {}
PENDING_REF_USER_COOLDOWN_SEC = 900.0
PENDING_REF_REFERRER_COOLDOWN_SEC = 20.0

def _claim_pending_ref_candidates(ref_id=None, limit=None, force=False):
    """Selects bounded pending referral candidates while enforcing cursor rotation and cooldowns."""
    global _PENDING_REF_CURSOR
    now_mono = time.monotonic()

    if ref_id is not None:
        rid = int(ref_id)
        batch_limit = max(1, int(limit or 20))
        with _PENDING_REF_LOCK:
            if not force and _PENDING_REF_REFERRER_NEXT_CHECK.get(rid, 0.0) > now_mono:
                return []
            if len(_PENDING_REF_REFERRER_NEXT_CHECK) > 2000:
                for k in [kk for kk, exp in _PENDING_REF_REFERRER_NEXT_CHECK.items() if exp <= now_mono]:
                    _PENDING_REF_REFERRER_NEXT_CHECK.pop(k, None)
            _PENDING_REF_REFERRER_NEXT_CHECK[rid] = now_mono + PENDING_REF_REFERRER_COOLDOWN_SEC
        with closing(get_db_connection()) as conn:
            c = conn.cursor()
            c.execute(
                "SELECT user_id, first_name, username FROM users "
                "WHERE referred_by = ? AND COALESCE(referral_verified, 0) = 0 "
                "ORDER BY user_id DESC LIMIT ?",
                (rid, batch_limit),
            )
            return c.fetchall()

    batch_limit = max(1, int(limit or 15))
    with _PENDING_REF_LOCK:
        cursor = int(_PENDING_REF_CURSOR)
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute(
            "SELECT user_id, first_name, username FROM users "
            "WHERE referred_by IS NOT NULL AND COALESCE(referral_verified, 0) = 0 AND user_id > ? "
            "ORDER BY user_id ASC LIMIT ?",
            (cursor, batch_limit),
        )
        rows = c.fetchall()
        if not rows and cursor > 0:
            c.execute(
                "SELECT user_id, first_name, username FROM users "
                "WHERE referred_by IS NOT NULL AND COALESCE(referral_verified, 0) = 0 AND user_id > 0 "
                "ORDER BY user_id ASC LIMIT ?",
                (batch_limit,),
            )
            rows = c.fetchall()

    eligible = []
    with _PENDING_REF_LOCK:
        if rows:
            _PENDING_REF_CURSOR = 0 if len(rows) < batch_limit else int(rows[-1][0])
        else:
            _PENDING_REF_CURSOR = 0
        if len(_PENDING_REF_USER_NEXT_CHECK) > 3000:
            for k in [kk for kk, exp in _PENDING_REF_USER_NEXT_CHECK.items() if exp <= now_mono]:
                _PENDING_REF_USER_NEXT_CHECK.pop(k, None)
        for row in rows:
            f_uid = int(row[0])
            if force or _PENDING_REF_USER_NEXT_CHECK.get(f_uid, 0.0) <= now_mono:
                _PENDING_REF_USER_NEXT_CHECK[f_uid] = now_mono + PENDING_REF_USER_COOLDOWN_SEC
                eligible.append(row)
    return eligible

def verify_pending_referrals(ref_id=None, limit=None, force=False):
    """Checks pending invited users who joined all channels without tapping Verify Joined."""
    pending = _claim_pending_ref_candidates(ref_id=ref_id, limit=limit, force=force)
    credited = 0
    for idx, (f_uid, f_name, f_uname) in enumerate(pending):
        try:
            joined, _st, api_err = check_user_channel_membership(f_uid, use_cache=False)
            if joined and not api_err:
                tg_obj = SimpleNamespace(first_name=f_name, username=f_uname) if (f_name or f_uname) else None
                if finalize_pending_referral_if_verified(f_uid, tg_user=tg_obj):
                    credited += 1
        except Exception as e:
            logger.warning("verify_pending_referrals error for uid=%s: %s", f_uid, e)
        if ref_id is None and idx + 1 < len(pending):
            time.sleep(0.05)
    return credited

def check_user_channel_membership(user_id, use_cache=True):
    """Checks whether user_id is a member of all REQUIRED_CHANNELS.

    Returns (all_joined: bool, statuses: list[dict], api_error: bool).
    """
    uid = int(user_id)
    if uid == ADMIN_ID:
        return True, [], False

    now_ts = time.time()
    if use_cache:
        with _FORCE_SUB_LOCK:
            cached = _FORCE_SUB_CACHE.get(uid)
            if cached and cached[0] and now_ts < cached[1]:
                return True, [], False

    statuses = []
    all_joined = True
    api_error = False

    for ch in REQUIRED_CHANNELS:
        joined = False
        try:
            member = bot.get_chat_member(ch["chat_id"], uid)
            status = getattr(member, "status", None)
            if status in _VALID_CHAT_MEMBER_STATUSES or (
                status == "restricted" and bool(getattr(member, "is_member", False))
            ):
                joined = True
        except ApiTelegramException as e:
            desc = str(e).lower()
            if "user not found" in desc or "participant_id_invalid" in desc:
                joined = False
            else:
                logger.warning("Force-sub check failed for %s (uid=%s): %s", ch["chat_id"], uid, e)
                api_error = True
        except Exception as e:
            logger.warning("Force-sub unexpected error for %s (uid=%s): %s", ch["chat_id"], uid, e)
            api_error = True

        if not joined:
            all_joined = False
        statuses.append(
            {
                "chat_id": ch["chat_id"],
                "url": ch["url"],
                "title": ch["title"],
                "joined": joined,
            }
        )

    with _FORCE_SUB_LOCK:
        if len(_FORCE_SUB_CACHE) > 2000:
            now_prune = time.time()
            for k_exp in [k for k, v in _FORCE_SUB_CACHE.items() if v[1] <= now_prune]:
                _FORCE_SUB_CACHE.pop(k_exp, None)
        if all_joined and not api_error:
            _FORCE_SUB_CACHE[uid] = (True, time.time() + FORCE_SUB_CACHE_TTL)
        else:
            _FORCE_SUB_CACHE.pop(uid, None)

    return (all_joined and not api_error), statuses, api_error

def build_force_sub_prompt(user_id, lang="en", statuses=None, api_error=False):
    """Builds the bilingual channel join & verify message and inline keyboard."""
    if not statuses:
        statuses = [dict(ch, joined=False) for ch in REQUIRED_CHANNELS]

    lines = []
    for s in statuses:
        icon = "✅" if s.get("joined") else "❌"
        state_lbl = (
            L(lang, "Joined", "যুক্ত আছেন")
            if s.get("joined")
            else L(lang, "Not Joined", "যুক্ত নন")
        )
        lines.append(f"{icon} <b>{esc(s['title'])}</b> — <i>{state_lbl}</i>")

    err_note = ""
    if api_error:
        err_note = (
            f"\n\n⚠️ <i>{L(lang, 'Could not verify right now due to a temporary connection issue. Please try again.', 'সাময়িক সংযোগ সমস্যার কারণে যাচাই করা যায়নি। অনুগ্রহ করে আবার চেষ্টা করুন।')}</i>"
        )

    text = build_header("🔒 <b>CHANNEL VERIFICATION REQUIRED</b>", "🔒 <b>চ্যানেল ভেরিফিকেশন প্রয়োজন</b>", lang) + (
        f"{L(lang, f'To use this bot, please join all {len(statuses)} official channels below and then tap <b>Verify Joined</b>:', f'বটটি ব্যবহার করতে নিচের {to_bn_digits(len(statuses))}টি অফিশিয়াল চ্যানেলে জয়েন করে <b>জয়েন করেছি (ভেরিফাই)</b> বাটনে চাপ দিন:')}\n\n"
        f"<blockquote>" + "\n".join(lines) + "</blockquote>" + err_note
    )

    markup = InlineKeyboardMarkup()
    for s in statuses:
        prefix = "✅" if s.get("joined") else "📢"
        markup.row(
            pbtn(
                f"{prefix} {s['title']}",
                url=s["url"],
                style="primary" if s.get("joined") else "success",
            )
        )
    markup.row(
        pbtn(
            L(lang, "✅ Verify Joined", "✅ জয়েন করেছি (ভেরিফাই)"),
            callback_data="verify_force_sub",
            style="success",
        )
    )
    return text, markup

def enforce_force_sub_message(message):
    """Blocks private message handlers until user joins all REQUIRED_CHANNELS."""
    uid = message.from_user.id
    joined, statuses, api_err = check_user_channel_membership(uid, use_cache=True)
    if joined:
        if uid != ADMIN_ID:
            finalize_pending_referral_if_verified(uid, tg_user=getattr(message, "from_user", None))
        return True
    user = get_user(uid)
    lang = get_user_lang(user)
    text, markup = build_force_sub_prompt(uid, lang=lang, statuses=statuses, api_error=api_err)
    safe_telegram_call(
        bot.send_message,
        message.chat.id,
        text,
        reply_markup=markup,
        reply_to_message_id=getattr(message, "message_id", None),
        user_id=uid,
        raise_on_other=False,
    )
    return False

def enforce_force_sub_callback(call):
    """Blocks callback handlers until user joins all REQUIRED_CHANNELS."""
    uid = call.from_user.id
    joined, statuses, api_err = check_user_channel_membership(uid, use_cache=True)
    if joined:
        if uid != ADMIN_ID:
            finalize_pending_referral_if_verified(uid, tg_user=getattr(call, "from_user", None))
        return True
    user = get_user(uid)
    lang = get_user_lang(user)
    try:
        ui_answer(
            call.id,
            L(
                lang,
                f"🔒 Please join all {len(REQUIRED_CHANNELS)} channels first!",
                f"🔒 অনুগ্রহ করে আগে {to_bn_digits(len(REQUIRED_CHANNELS))}টি চ্যানেলে জয়েন করুন!",
            ),
            show_alert=True,
        )
    except Exception:
        pass
    text, markup = build_force_sub_prompt(uid, lang=lang, statuses=statuses, api_error=api_err)
    render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)
    return False

_SPAM_LOCK = threading.Lock()
_SPAM_STATE = {}
SPAM_BURST_WINDOW_SEC = 10.0
SPAM_BURST_LIMIT = 8
SPAM_MUTE_SEC = 15.0

def check_user_anti_spam(user_id, kind="msg"):
    """Enforces per-user burst rate limit (>8 req/10s -> 15s silent mute). Returns (allowed, hard_muted)."""
    if user_id is None:
        return True, False
    try:
        if int(user_id) == ADMIN_ID:
            return True, False
    except Exception:
        pass

    uid = str(user_id)
    now = time.monotonic()

    with _SPAM_LOCK:
        if len(_SPAM_STATE) > 5000:
            cutoff = now - 60.0
            stale = [k for k, v in _SPAM_STATE.items() if v["last"] < cutoff and v["muted_until"] < now]
            for k in stale:
                del _SPAM_STATE[k]

        st = _SPAM_STATE.get(uid)
        if st is None:
            st = {"last": 0.0, "hits": [], "muted_until": 0.0}
            _SPAM_STATE[uid] = st

        if now < st["muted_until"]:
            return False, True

        st["hits"] = [t for t in st["hits"] if now - t < SPAM_BURST_WINDOW_SEC]
        st["hits"].append(now)
        st["last"] = now

        if len(st["hits"]) > SPAM_BURST_LIMIT:
            st["muted_until"] = now + SPAM_MUTE_SEC
            logger.warning("Anti-spam burst mute (%ds) triggered for uid=%s", int(SPAM_MUTE_SEC), uid)
            return False, True

        return True, False

def ensure_private_message(message):
    """Blocks bot commands in group/supergroup/channel chats and enforces anti-spam + channel membership."""
    if getattr(message.chat, "type", None) != "private":
        try:
            bot.reply_to(
                message,
                apply_premium_emojis(
                    "🔒 For your privacy, this bot only works in private (DM) chats.\n"
                    "🔒 নিরাপত্তার জন্য এই বটটি শুধুমাত্র প্রাইভেট (DM) চ্যাটে কাজ করে।"
                )
            )
        except Exception:
            pass
        return False
    if getattr(message, "from_user", None):
        allowed, _ = check_user_anti_spam(message.from_user.id, kind="msg")
        if not allowed:
            return False
        clear_bot_blocked(message.from_user.id)
        return enforce_force_sub_message(message)
    return True

def ensure_private_callback(call):
    """Blocks inline callbacks outside private chats and enforces anti-spam + channel membership."""
    if not call.message or getattr(call.message.chat, "type", None) != "private":
        try:
            ui_answer(call.id, "🔒 Private DM chat only!", show_alert=True)
        except Exception:
            pass
        return False
    if getattr(call, "from_user", None):
        allowed, hard_muted = check_user_anti_spam(call.from_user.id, kind="cb")
        if not allowed:
            if not hard_muted:
                try:
                    ui_answer(call.id)
                except Exception:
                    pass
            return False
        clear_bot_blocked(call.from_user.id)
        if getattr(call, "data", None) not in ("verify_force_sub", "close_message"):
            return enforce_force_sub_callback(call)
    return True

# ================= PER-USER CONCURRENCY & RATE LIMITING =================
_USER_LOCKS_GUARD = threading.Lock()
_USER_LOCKS = {}

def get_user_lock(user_id):
    """Returns a re-entrant lock scoped to a specific Telegram user_id."""
    uid = str(user_id)
    with _USER_LOCKS_GUARD:
        lock = _USER_LOCKS.get(uid)
        if lock is None:
            lock = threading.RLock()
            _USER_LOCKS[uid] = lock
        return lock

_OP_LOCK = threading.Lock()
_ACTIVE_USER_OPS = set()
_OTP_SEND_HISTORY = {}
_OTP_FAIL_COUNTS = {}

def acquire_user_op(op_name, user_id):
    key = (op_name, str(user_id))
    with _OP_LOCK:
        if key in _ACTIVE_USER_OPS:
            return False
        _ACTIVE_USER_OPS.add(key)
        return True

def release_user_op(op_name, user_id):
    key = (op_name, str(user_id))
    with _OP_LOCK:
        _ACTIVE_USER_OPS.discard(key)

def check_otp_send_rate_limit(user_id, msisdn, lang="en"):
    """Enforces per-user cooldown (45s) and 15-min cap (8 requests) on OTP dispatch."""
    now = time.time()
    with _OP_LOCK:
        if len(_OTP_SEND_HISTORY) > 1000:
            for k_old in list(_OTP_SEND_HISTORY.keys()):
                kept = [t for t in _OTP_SEND_HISTORY[k_old] if now - t < 900]
                if kept:
                    _OTP_SEND_HISTORY[k_old] = kept
                else:
                    del _OTP_SEND_HISTORY[k_old]
        for scope_key, min_interval, max_window_hits in [
            (f"uid:{user_id}", 45, 8),
            (f"msisdn:{msisdn}", 45, 8),
        ]:
            hist = [t for t in _OTP_SEND_HISTORY.get(scope_key, []) if now - t < 900]
            if hist:
                _OTP_SEND_HISTORY[scope_key] = hist
            else:
                _OTP_SEND_HISTORY.pop(scope_key, None)
            if hist and (now - hist[-1]) < min_interval:
                wait_s = int(min_interval - (now - hist[-1])) + 1
                if lang == "bn":
                    return False, f"অনুগ্রহ করে {wait_s} সেকেন্ড অপেক্ষা করে আবার OTP পাঠান।"
                return False, f"Please wait {wait_s} seconds before requesting another OTP."
            if len(hist) >= max_window_hits:
                if lang == "bn":
                    return False, "অতিরিক্ত OTP অনুরোধ করা হয়েছে। নিরাপত্তার স্বার্থে ১৫ মিনিট পর আবার চেষ্টা করুন।"
                return False, "Too many OTP requests. For security, please try again after 15 minutes."
        for scope_key in (f"uid:{user_id}", f"msisdn:{msisdn}"):
            _OTP_SEND_HISTORY.setdefault(scope_key, []).append(now)
    return True, ""

def rollback_otp_send_attempt(user_id, msisdn):
    """Refunds the most recent OTP send attempt when upstream dispatch fails."""
    with _OP_LOCK:
        for scope_key in (f"uid:{user_id}", f"msisdn:{msisdn}"):
            hist = _OTP_SEND_HISTORY.get(scope_key)
            if hist:
                hist.pop()
                if not hist:
                    _OTP_SEND_HISTORY.pop(scope_key, None)

# ================= THREAD-SAFE HTTP POOLING (COOKIE ISOLATED) =================
class _BlockAllCookiePolicy(http.cookiejar.DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False

_THREAD_LOCAL = threading.local()

def get_api_session():
    """Returns a thread-local HTTPS session with Keep-Alive and zero cross-user cookies."""
    sess = getattr(_THREAD_LOCAL, "api_session", None)
    if sess is None:
        sess = requests.Session()
        retries = Retry(total=2, backoff_factor=0.2, status_forcelist=[500, 502, 503, 504])
        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10, max_retries=retries)
        sess.mount("https://", adapter)
        sess.cookies.set_policy(_BlockAllCookiePolicy())
        _THREAD_LOCAL.api_session = sess
    return sess

def api_get(url, **kwargs):
    return get_api_session().get(url, **kwargs)

def api_post(url, **kwargs):
    return get_api_session().post(url, **kwargs)

def _request_with_429_retry(method, url, headers=None, params=None, json_data=None, timeout=12, max_retries=2):
    """Executes an HTTP request via api_get/api_post with bounded backoff on 429 and transient GET errors."""
    method_up = method.upper()
    attempt = 0
    while True:
        try:
            if method_up == "GET":
                r = api_get(url, headers=headers, params=params, timeout=timeout)
            else:
                r = api_post(url, headers=headers, params=params, json=json_data or {}, timeout=timeout)
        except Exception as exc:
            if method_up == "GET" and attempt < max_retries:
                wait_s = min(1.5 * (attempt + 1), 6.0)
                logger.warning("HTTP GET retry (%s) after error: %s (sleep %.1fs)", url.split("?")[0], exc, wait_s)
                time.sleep(wait_s)
                attempt += 1
                continue
            raise

        status_code = getattr(r, "status_code", 200)
        retry_statuses = (429, 500, 502, 503, 504) if method_up == "GET" else (429,)
        if status_code in retry_statuses and attempt < max_retries:
            hdrs = getattr(r, "headers", None) or {}
            raw_ra = hdrs.get("Retry-After") or hdrs.get("retry-after")
            try:
                wait_s = min(max(float(raw_ra), 0.0), 8.0) if raw_ra is not None else 1.5 * (attempt + 1)
            except Exception:
                wait_s = 1.5 * (attempt + 1)
            logger.warning("HTTP %s retry (%s): sleeping %.1fs", status_code, url.split("?")[0], wait_s)
            if wait_s > 0:
                time.sleep(wait_s)
            attempt += 1
            continue
        return r

class _RatePacer:
    """Thread-safe minimum-interval pacer so batch jobs stay below per-minute API rate limits."""
    def __init__(self, min_interval_sec=1.6):
        self.min_interval = max(0.0, float(min_interval_sec))
        self._lock = threading.Lock()
        self._next_ts = 0.0

    def wait_turn(self):
        if self.min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            if now < self._next_ts:
                delay = self._next_ts - now
                self._next_ts += self.min_interval
            else:
                delay = 0.0
                self._next_ts = now + self.min_interval
        if delay > 0:
            time.sleep(delay)

# Bounded worker threads for 256MB Fly.io container (uses TeleBot's per-thread session isolation)
BOT_THREADS = max(4, min(25, int(os.environ.get("BOT_THREADS", "10").strip() or "10")))
bot = telebot.TeleBot(BOT_TOKEN, num_threads=BOT_THREADS, parse_mode="HTML")
app = Flask(__name__)

# ================= UI HELPERS, I18N & PACK CONFIG =================
_BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
HUB_DIVIDER = "━━━━━━━━━━━━━━━━━━━━━"

# Verified Telegram Premium Custom Emoji IDs prioritizing user's clean UI icon packs:
# TgAndroidIcons, TgPremiumIcons, VerificationEmojiPack (+ gap icons from GBListing, Udif7rr7, DSPSIR)
PREMIUM_EMOJI_MAP = {
    "🎁": ("5875180111744995604", "🎁"),
    "📊": ("5877485980901971030", "📊"),
    "🛒": ("5983399041197675256", "🏪"),
    "⏰": ("5985616167740379273", "⏰"),
    "⏱️": ("5897490345133872272", "⏱"),
    "⏱": ("5897490345133872272", "⏱"),
    "⏳": ("5960751816084820359", "⏲️"),
    "🕒": ("5778605968208170641", "🕒"),
    "🕛": ("5778605968208170641", "🕒"),
    "🚪": ("5877341274863832725", "🚪"),
    "🔑": ("6005570495603282482", "🔑"),
    "📱": ("6035206109248098882", "📱"),
    "📲": ("5931250188239770853", "📲"),
    "🔥": ("6008118472066732010", "🔥"),
    "🪙": ("5996797032763760544", "🪙"),
    "✅": ("6183748906094953994", "✅"),
    "❌": ("5778527486270770928", "❌"),
    "🟢": ("6084839855127267936", "🟢"),
    "🔴": ("5967333011652350314", "🔴"),
    "⚪": ("5994324703559290598", "⚪️"),
    "⚠️": ("5881702736843511327", "⚠️"),
    "⚠": ("5881702736843511327", "⚠️"),
    "⚡️": ("5843553939672274145", "⚡️"),
    "⚡": ("5843553939672274145", "⚡️"),
    "⛔️": ("5872829476143894491", "🚫"),
    "⛔": ("5872829476143894491", "🚫"),
    "🚫": ("5872829476143894491", "🚫"),
    "🔒": ("5879895758202735862", "🔒"),
    "🔓": ("6034962180875490251", "🔓"),
    "🛡️": ("5926783847453692661", "🛡"),
    "🛡": ("5926783847453692661", "🛡"),
    "🏠": ("5967822972931542886", "🏠"),
    "⬅️": ("5875082500023258804", "⬅️"),
    "⬅": ("5875082500023258804", "⬅️"),
    "➡️": ("5877468380125990242", "➡️"),
    "➡": ("5877468380125990242", "➡️"),
    "🔄": ("5839200986022812209", "🔄"),
    "▶️": ("6084704202880191624", "▶️"),
    "▶": ("6084704202880191624", "▶️"),
    "⏸️": ("5042036407137207122", "⏸"),
    "⏸": ("5042036407137207122", "⏸"),
    "🔔": ("5909201569898827582", "🔔"),
    "🔕": ("5909123362839335003", "🔕"),
    "✨": ("5848021027782661221", "🌟"),
    "🎉": ("5994502837327892086", "🎉"),
    "💰": ("5811989245761426317", "💰"),
    "💸": ("5967390100357648692", "💵"),
    "🏆": ("5961051261204696786", "🥇"),
    "💎": ("5963312935148195483", "💎"),
    "💡": ("5042264341051605743", "💡"),
    "💣": ("6084620910579420585", "💣"),
    "💬": ("5886666250158870040", "💬"),
    "📞": ("5897567714674741148", "📞"),
    "📢": ("5771695636411847302", "📢"),
    "📣": ("5771695636411847302", "📢"),
    "📦": ("5924720918826848520", "📦"),
    "🌐": ("5879585266426973039", "🌐"),
    "👉": ("5877468380125990242", "➡️"),
    "🔍": ("5874960879434338403", "🔎"),
    "📌": ("5908961403917570106", "📌"),
    "📅": ("5967412305338568701", "📅"),
    "🗓️": ("5967412305338568701", "📅"),
    "🗓": ("5967412305338568701", "📅"),
    "✍️": ("5879841310902324730", "✏️"),
    "✍": ("5879841310902324730", "✏️"),
    "📝": ("6008090211181923982", "📝"),
    "📋": ("5839323457015256759", "📄"),
    "📄": ("5839323457015256759", "📄"),
    "⚙️": ("5877260593903177342", "⚙"),
    "⚙": ("5877260593903177342", "⚙"),
    "ℹ️": ("5879785854284599288", "ℹ️"),
    "ℹ": ("5879785854284599288", "ℹ️"),
    "🆔": ("5936017305585586269", "🪪"),
    "👤": ("5771887475421090729", "👤"),
    "👥": ("5915556996215476302", "👥"),
    "🤖": ("5983582264502523326", "🤖"),
    "🎡": ("5785326857587003471", "🪄"),
    "🎯": ("6192697165513492134", "⭐"),
    "📺": ("5836749569014109509", "📺"),
    "🌙": ("5041906342642582678", "🌙"),
    "🌅": ("6005924903419646424", "🌞"),
    "☀️": ("6005924903419646424", "🌞"),
    "☀": ("6005924903419646424", "🌞"),
    "🌆": ("6005928962163742139", "🌝"),
    "🌃": ("5041906342642582678", "🌙"),
    "👋": ("5994750571041525522", "👋"),
    "🚀": ("6147654280112248427", "🚀"),
    "0️⃣": ("6118457393081749065", "0️⃣"),
    "1️⃣": ("5780689203440390462", "1️⃣"),
    "2️⃣": ("6084472459329800521", "2️⃣"),
    "3️⃣": ("6084542458706791202", "3️⃣"),
    "4️⃣": ("6084822481984555965", "4️⃣"),
    "5️⃣": ("6084727812315416934", "5️⃣"),
    "6️⃣": ("6084475976908016761", "6️⃣"),
    "7️⃣": ("6084737347142814416", "7️⃣"),
    "8️⃣": ("6084508854882667246", "8️⃣"),
    "9️⃣": ("6120529628902721739", "9️⃣"),
}

_EMOJI_KEYS_SORTED = sorted(PREMIUM_EMOJI_MAP.keys(), key=len, reverse=True)
_EMOJI_ALT_PATTERN = "|".join(re.escape(k) for k in _EMOJI_KEYS_SORTED)

# ================= EMOJI PICKER SYSTEM =================
# Admin-only live emoji customization for all bot emoji slots.
# Config persisted to DATA_DIR/emoji_config.json.

PACK_CATALOG = [
    ("TgAndroidIcons",                        "Telegram Android Icons"),
    ("TgPremiumIcons",                        "Telegram Premium"),
    ("VerificationEmojiPack",                 "Verification Emoji"),
    ("theopenemojis",                         "The Open Emojis"),
    ("GBListing",                             "GBListing Pack"),
    ("DSPSIR_by_TgEmojis_bot",               "DSPSIR Pack"),
    ("WizardOP_by_TgEmojis_bot",             "WizardOP Pack"),
    ("emoji_XtremistQFS_by_TgEmodziBot",     "XtremistQFS Pack"),
    ("Udif7rr7_by_fStikBot",                 "Udif7rr7 Pack"),
    ("sti_e4de8_by_TgEmodziBot",             "sti_e4de8 Pack"),
    ("WTG_Emoji",                             "WTG Emoji Pack"),
    ("Allappicons_by_TgEmodziBot",           "Allappicons Pack"),
    ("Statusanimatedbytaraxd",               "Status Animated Pack"),
    ("CenterOfEmoji65958573",                "CenterOfEmoji Tech"),
    ("GiveawayEmojiPack",                    "Giveaway Emoji Pack"),
    ("Best_Emoji_Pack_67412_by_TgEmojis_bot","Best Emoji Pack"),
    ("U888_brazil_1_by_MoiStikiBot",         "Brazil Emoji Pack"),
    ("StatusPack",                            "Status Pack"),
    ("NewsEmoji",                             "News Emoji Pack"),
    ("HASHMAKVPNNNN",                         "HASHMAKVPN Pack"),
    ("CenterOfEmoji22890889",                "CenterOfEmoji V2"),
    ("IconsEmoji_JABA",                       "Icons Emoji JABA"),
]

# Maps slot_key → {"label": display name, "keys": list of PREMIUM_EMOJI_MAP keys that share this slot}
EMOJI_SLOTS = [
    ("gift",   {"label": "🎁 Claim Daily Button",         "keys": ["🎁"]}),
    ("chart",  {"label": "📊 Balance & Usage Button",     "keys": ["📊"]}),
    ("store",  {"label": "🛒 Coin Store Button",          "keys": ["🛒"]}),
    ("clock",  {"label": "⏰ Auto-Claim Button",           "keys": ["⏰","⏱️","⏱","⏳","🕒","🕛"]}),
    ("refresh",{"label": "🔄 Refresh Button",             "keys": ["🔄"]}),
    ("door",   {"label": "🚪 Logout Button",              "keys": ["🚪"]}),
    ("key",    {"label": "🔑 Login / Key Icon",           "keys": ["🔑"]}),
    ("phone",  {"label": "📱 Phone / SIM Icon",           "keys": ["📱","📲"]}),
    ("ok",     {"label": "✅ Success Icon",               "keys": ["✅"]}),
    ("no",     {"label": "❌ Error Icon",                 "keys": ["❌"]}),
    ("warn",   {"label": "⚠️ Warning Icon",               "keys": ["⚠️","⚠"]}),
    ("zap",    {"label": "⚡ Lightning Icon",             "keys": ["⚡️","⚡"]}),
    ("ban",    {"label": "🚫 Ban / Block Icon",           "keys": ["🚫","⛔️","⛔"]}),
    ("lock",   {"label": "🔒 Lock Icon",                  "keys": ["🔒"]}),
    ("unlock", {"label": "🔓 Unlock Icon",                "keys": ["🔓"]}),
    ("shield", {"label": "🛡 Shield Icon",                "keys": ["🛡️","🛡"]}),
    ("home",   {"label": "🏠 Home / Back Button",         "keys": ["🏠"]}),
    ("left",   {"label": "⬅️ Back Arrow Button",          "keys": ["⬅️","⬅"]}),
    ("right",  {"label": "➡️ Next Arrow Button",          "keys": ["➡️","➡","👉"]}),
    ("play",   {"label": "▶️ Play / Resume Button",       "keys": ["▶️","▶"]}),
    ("pause",  {"label": "⏸️ Pause Button",               "keys": ["⏸️","⏸"]}),
    ("bell",   {"label": "🔔 Notification On",            "keys": ["🔔"]}),
    ("mute",   {"label": "🔕 Notification Off",           "keys": ["🔕"]}),
    ("fire",   {"label": "🔥 Streak / Fire Icon",         "keys": ["🔥"]}),
    ("coin",   {"label": "🪙 Coin Icon",                  "keys": ["🪙"]}),
    ("money",  {"label": "💰 Balance / Money Icon",       "keys": ["💰"]}),
    ("cash",   {"label": "💸 Cash / Cashout Icon",        "keys": ["💸"]}),
    ("gem",    {"label": "💎 Diamond / Premium Icon",     "keys": ["💎"]}),
    ("trophy", {"label": "🏆 Trophy / Rank Icon",         "keys": ["🏆"]}),
    ("star",   {"label": "✨ Sparkle / Star Icon",        "keys": ["✨"]}),
    ("party",  {"label": "🎉 Party / Celebrate Icon",    "keys": ["🎉"]}),
    ("idea",   {"label": "💡 Tip / Info Light Icon",      "keys": ["💡"]}),
    ("bomb",   {"label": "💣 Danger / Reset Icon",        "keys": ["💣"]}),
    ("chat",   {"label": "💬 Chat / Support Icon",        "keys": ["💬","📞"]}),
    ("mega",   {"label": "📢 Announcement Icon",          "keys": ["📢","📣"]}),
    ("pkg",    {"label": "📦 Package Icon",               "keys": ["📦"]}),
    ("globe",  {"label": "🌐 Globe / Internet Icon",      "keys": ["🌐"]}),
    ("search", {"label": "🔍 Search Icon",                "keys": ["🔍"]}),
    ("pin",    {"label": "📌 Pin / Important Icon",       "keys": ["📌"]}),
    ("cal",    {"label": "📅 Calendar / Date Icon",       "keys": ["📅","🗓️","🗓"]}),
    ("pen",    {"label": "✍️ Edit / Write Icon",          "keys": ["✍️","✍"]}),
    ("note",   {"label": "📝 Note / Log Icon",            "keys": ["📝"]}),
    ("doc",    {"label": "📄 Document Icon",              "keys": ["📄","📋"]}),
    ("gear",   {"label": "⚙️ Settings Icon",              "keys": ["⚙️","⚙"]}),
    ("info",   {"label": "ℹ️ Info Icon",                  "keys": ["ℹ️","ℹ"]}),
    ("idbadge",{"label": "🆔 ID Badge Icon",              "keys": ["🆔"]}),
    ("user",   {"label": "👤 User / Profile Icon",        "keys": ["👤","👥"]}),
    ("robot",  {"label": "🤖 Bot / Robot Icon",           "keys": ["🤖"]}),
    ("magic",  {"label": "🎡 Magic / Animate Icon",       "keys": ["🎡"]}),
    ("target", {"label": "🎯 Target / Goal Icon",         "keys": ["🎯"]}),
    ("tv",     {"label": "📺 TV / Media Icon",            "keys": ["📺"]}),
    ("green",  {"label": "🟢 Active / Online Dot",        "keys": ["🟢"]}),
    ("red",    {"label": "🔴 Inactive / Offline Dot",     "keys": ["🔴"]}),
    ("white",  {"label": "⚪ Neutral / Paused Dot",      "keys": ["⚪"]}),
    ("moon",   {"label": "🌙 Night / Moon Icon",          "keys": ["🌙","🌃"]}),
    ("sun",    {"label": "☀️ Day / Sun Icon",             "keys": ["🌅","☀️","☀","🌆"]}),
    ("wave",   {"label": "👋 Welcome / Wave Icon",        "keys": ["👋"]}),
    ("rocket", {"label": "🚀 Rocket / Launch Icon",       "keys": ["🚀"]}),
]
# Build quick lookup dict for slot handlers
_SLOT_DICT = dict(EMOJI_SLOTS)

# Default PREMIUM_EMOJI_MAP snapshot (slot_key → (emoji_id, alt))
_DEFAULT_SLOT_VALUES = {
    "gift":    (PREMIUM_EMOJI_MAP["🎁"][0],   PREMIUM_EMOJI_MAP["🎁"][1]),
    "chart":   (PREMIUM_EMOJI_MAP["📊"][0],   PREMIUM_EMOJI_MAP["📊"][1]),
    "store":   (PREMIUM_EMOJI_MAP["🛒"][0],   PREMIUM_EMOJI_MAP["🛒"][1]),
    "clock":   (PREMIUM_EMOJI_MAP["⏰"][0],   PREMIUM_EMOJI_MAP["⏰"][1]),
    "refresh": (PREMIUM_EMOJI_MAP["🔄"][0],   PREMIUM_EMOJI_MAP["🔄"][1]),
    "door":    (PREMIUM_EMOJI_MAP["🚪"][0],   PREMIUM_EMOJI_MAP["🚪"][1]),
    "key":     (PREMIUM_EMOJI_MAP["🔑"][0],   PREMIUM_EMOJI_MAP["🔑"][1]),
    "phone":   (PREMIUM_EMOJI_MAP["📱"][0],   PREMIUM_EMOJI_MAP["📱"][1]),
    "ok":      (PREMIUM_EMOJI_MAP["✅"][0],   PREMIUM_EMOJI_MAP["✅"][1]),
    "no":      (PREMIUM_EMOJI_MAP["❌"][0],   PREMIUM_EMOJI_MAP["❌"][1]),
    "warn":    (PREMIUM_EMOJI_MAP["⚠️"][0],  PREMIUM_EMOJI_MAP["⚠️"][1]),
    "zap":     (PREMIUM_EMOJI_MAP["⚡"][0],   PREMIUM_EMOJI_MAP["⚡"][1]),
    "ban":     (PREMIUM_EMOJI_MAP["🚫"][0],   PREMIUM_EMOJI_MAP["🚫"][1]),
    "lock":    (PREMIUM_EMOJI_MAP["🔒"][0],   PREMIUM_EMOJI_MAP["🔒"][1]),
    "unlock":  (PREMIUM_EMOJI_MAP["🔓"][0],   PREMIUM_EMOJI_MAP["🔓"][1]),
    "shield":  (PREMIUM_EMOJI_MAP["🛡"][0],   PREMIUM_EMOJI_MAP["🛡"][1]),
    "home":    (PREMIUM_EMOJI_MAP["🏠"][0],   PREMIUM_EMOJI_MAP["🏠"][1]),
    "left":    (PREMIUM_EMOJI_MAP["⬅️"][0],  PREMIUM_EMOJI_MAP["⬅️"][1]),
    "right":   (PREMIUM_EMOJI_MAP["➡️"][0],  PREMIUM_EMOJI_MAP["➡️"][1]),
    "play":    (PREMIUM_EMOJI_MAP["▶️"][0],  PREMIUM_EMOJI_MAP["▶️"][1]),
    "pause":   (PREMIUM_EMOJI_MAP["⏸"][0],   PREMIUM_EMOJI_MAP["⏸"][1]),
    "bell":    (PREMIUM_EMOJI_MAP["🔔"][0],   PREMIUM_EMOJI_MAP["🔔"][1]),
    "mute":    (PREMIUM_EMOJI_MAP["🔕"][0],   PREMIUM_EMOJI_MAP["🔕"][1]),
    "fire":    (PREMIUM_EMOJI_MAP["🔥"][0],   PREMIUM_EMOJI_MAP["🔥"][1]),
    "coin":    (PREMIUM_EMOJI_MAP["🪙"][0],   PREMIUM_EMOJI_MAP["🪙"][1]),
    "money":   (PREMIUM_EMOJI_MAP["💰"][0],   PREMIUM_EMOJI_MAP["💰"][1]),
    "cash":    (PREMIUM_EMOJI_MAP["💸"][0],   PREMIUM_EMOJI_MAP["💸"][1]),
    "gem":     (PREMIUM_EMOJI_MAP["💎"][0],   PREMIUM_EMOJI_MAP["💎"][1]),
    "trophy":  (PREMIUM_EMOJI_MAP["🏆"][0],   PREMIUM_EMOJI_MAP["🏆"][1]),
    "star":    (PREMIUM_EMOJI_MAP["✨"][0],   PREMIUM_EMOJI_MAP["✨"][1]),
    "party":   (PREMIUM_EMOJI_MAP["🎉"][0],   PREMIUM_EMOJI_MAP["🎉"][1]),
    "idea":    (PREMIUM_EMOJI_MAP["💡"][0],   PREMIUM_EMOJI_MAP["💡"][1]),
    "bomb":    (PREMIUM_EMOJI_MAP["💣"][0],   PREMIUM_EMOJI_MAP["💣"][1]),
    "chat":    (PREMIUM_EMOJI_MAP["💬"][0],   PREMIUM_EMOJI_MAP["💬"][1]),
    "mega":    (PREMIUM_EMOJI_MAP["📢"][0],   PREMIUM_EMOJI_MAP["📢"][1]),
    "pkg":     (PREMIUM_EMOJI_MAP["📦"][0],   PREMIUM_EMOJI_MAP["📦"][1]),
    "globe":   (PREMIUM_EMOJI_MAP["🌐"][0],   PREMIUM_EMOJI_MAP["🌐"][1]),
    "search":  (PREMIUM_EMOJI_MAP["🔍"][0],   PREMIUM_EMOJI_MAP["🔍"][1]),
    "pin":     (PREMIUM_EMOJI_MAP["📌"][0],   PREMIUM_EMOJI_MAP["📌"][1]),
    "cal":     (PREMIUM_EMOJI_MAP["📅"][0],   PREMIUM_EMOJI_MAP["📅"][1]),
    "pen":     (PREMIUM_EMOJI_MAP["✍️"][0],  PREMIUM_EMOJI_MAP["✍️"][1]),
    "note":    (PREMIUM_EMOJI_MAP["📝"][0],   PREMIUM_EMOJI_MAP["📝"][1]),
    "doc":     (PREMIUM_EMOJI_MAP["📄"][0],   PREMIUM_EMOJI_MAP["📄"][1]),
    "gear":    (PREMIUM_EMOJI_MAP["⚙️"][0],  PREMIUM_EMOJI_MAP["⚙️"][1]),
    "info":    (PREMIUM_EMOJI_MAP["ℹ️"][0],  PREMIUM_EMOJI_MAP["ℹ️"][1]),
    "idbadge": (PREMIUM_EMOJI_MAP["🆔"][0],  PREMIUM_EMOJI_MAP["🆔"][1]),
    "user":    (PREMIUM_EMOJI_MAP["👤"][0],   PREMIUM_EMOJI_MAP["👤"][1]),
    "robot":   (PREMIUM_EMOJI_MAP["🤖"][0],   PREMIUM_EMOJI_MAP["🤖"][1]),
    "magic":   (PREMIUM_EMOJI_MAP["🎡"][0],   PREMIUM_EMOJI_MAP["🎡"][1]),
    "target":  (PREMIUM_EMOJI_MAP["🎯"][0],   PREMIUM_EMOJI_MAP["🎯"][1]),
    "tv":      (PREMIUM_EMOJI_MAP["📺"][0],   PREMIUM_EMOJI_MAP["📺"][1]),
    "green":   (PREMIUM_EMOJI_MAP["🟢"][0],   PREMIUM_EMOJI_MAP["🟢"][1]),
    "red":     (PREMIUM_EMOJI_MAP["🔴"][0],   PREMIUM_EMOJI_MAP["🔴"][1]),
    "white":   (PREMIUM_EMOJI_MAP["⚪"][0],   PREMIUM_EMOJI_MAP["⚪"][1]),
    "moon":    (PREMIUM_EMOJI_MAP["🌙"][0],   PREMIUM_EMOJI_MAP["🌙"][1]),
    "sun":     (PREMIUM_EMOJI_MAP["☀️"][0],  PREMIUM_EMOJI_MAP["☀️"][1]),
    "wave":    (PREMIUM_EMOJI_MAP["👋"][0],   PREMIUM_EMOJI_MAP["👋"][1]),
    "rocket":  (PREMIUM_EMOJI_MAP["🚀"][0],   PREMIUM_EMOJI_MAP["🚀"][1]),
}

_pack_cache: dict = {}   # pack_name → list[(emoji_id, alt)]

def _get_emoji_config_path():
    base = os.environ.get("DATA_DIR", BASE_DIR).strip() or BASE_DIR
    return os.path.join(base, "emoji_config.json")

def load_emoji_config() -> dict:
    """Returns {slot_key: (emoji_id, alt)} from persistent config, empty dict on first run."""
    try:
        with open(_get_emoji_config_path(), "r", encoding="utf-8") as f:
            raw = json.load(f)
        return {k: tuple(v) for k, v in raw.items() if isinstance(v, (list, tuple)) and len(v) == 2}
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning("emoji_config load error: %s", e)
        return {}

def save_emoji_config(config: dict):
    """Persists {slot_key: (emoji_id, alt)} to disk."""
    try:
        with open(_get_emoji_config_path(), "w", encoding="utf-8") as f:
            json.dump({k: list(v) for k, v in config.items()}, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning("emoji_config save error: %s", e)

def _set_slot_map_value(slot_key: str, emoji_id: str, alt: str):
    """Applies (emoji_id, alt) to all PREMIUM_EMOJI_MAP keys belonging to slot_key."""
    slot = _SLOT_DICT.get(slot_key)
    if not slot:
        return False
    for em_key in slot["keys"]:
        if em_key in PREMIUM_EMOJI_MAP:
            PREMIUM_EMOJI_MAP[em_key] = (emoji_id, alt)
    return True

def apply_emoji_override(slot_key: str, emoji_id: str, alt: str):
    """Updates all PREMIUM_EMOJI_MAP keys belonging to this slot and persists the change."""
    if not _set_slot_map_value(slot_key, emoji_id, alt):
        return
    cfg = load_emoji_config()
    cfg[slot_key] = (emoji_id, alt)
    save_emoji_config(cfg)

def _boot_apply_emoji_overrides():
    """Called at startup to replay any saved emoji overrides onto PREMIUM_EMOJI_MAP."""
    cfg = load_emoji_config()
    applied = 0
    for slot_key, (emoji_id, alt) in cfg.items():
        if _set_slot_map_value(slot_key, emoji_id, alt):
            applied += 1
    if applied:
        logger.info("Loaded %d emoji override(s) from emoji_config.json", applied)

def fetch_pack_emojis(pack_name: str) -> list:
    """Returns [(emoji_id, alt), ...] for a pack; caches in memory.
    Uses bot.token (already loaded from BOT_TOKEN env var) — works on Fly.io."""
    if pack_name in _pack_cache:
        return _pack_cache[pack_name]
    tok = ""
    try:
        import urllib.request as _ur
        tok = bot.token  # bot is already initialised with BOT_TOKEN from env
        url = f"https://api.telegram.org/bot{tok}/getStickerSet?name={pack_name}"
        with _ur.urlopen(url, timeout=20) as resp:
            r = json.loads(resp.read())
        if isinstance(r, dict) and r.get("ok"):
            pairs = [
                (str(s["custom_emoji_id"]), s.get("emoji") or "✨")
                for s in _as_dict(r.get("result")).get("stickers", [])
                if isinstance(s, dict) and s.get("custom_emoji_id")
            ]
            if pairs:
                _pack_cache[pack_name] = pairs
            logger.info("fetch_pack_emojis(%s): cached %d emojis", pack_name, len(pairs))
            return pairs
        logger.warning("fetch_pack_emojis(%s) API error: %s", pack_name, _as_dict(r).get("description"))
    except Exception as e:
        safe_err = str(e).replace(tok, "[REDACTED]") if tok else str(e)
        logger.warning("fetch_pack_emojis(%s) error: %s", pack_name, safe_err)
    return []

# ---- UI Builders ----
_EP_SLOTS_PER_PAGE = 8
_EP_GRID_PER_PAGE  = 25   # 5×5

def _ep_current_pair(slot_key: str):
    """Returns (emoji_id, alt) for a slot from live PREMIUM_EMOJI_MAP."""
    slot = _SLOT_DICT.get(slot_key)
    if slot and slot["keys"]:
        first_key = slot["keys"][0]
        if first_key in PREMIUM_EMOJI_MAP:
            return PREMIUM_EMOJI_MAP[first_key]
    return ("", "✨")

def _ep_current(slot_key: str) -> str:
    """Returns the current emoji_id for a slot (from live PREMIUM_EMOJI_MAP)."""
    return _ep_current_pair(slot_key)[0]

def build_ep_slot_list(page: int = 0):
    """Returns (text, markup) for the emoji slot selector page."""
    total = len(EMOJI_SLOTS)
    total_pages = max(1, (total + _EP_SLOTS_PER_PAGE - 1) // _EP_SLOTS_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    start = page * _EP_SLOTS_PER_PAGE
    chunk = EMOJI_SLOTS[start: start + _EP_SLOTS_PER_PAGE]

    text = (
        "✨ <b>EMOJI CUSTOMIZER</b>\n"
        f"{HUB_DIVIDER}\n\n"
        "<blockquote>"
        f"📋 <b>Slots:</b> <code>{total}</code> total  |  "
        f"📦 <b>Packs:</b> <code>{len(PACK_CATALOG)}</code> available\n\n"
        "👉 Select the emoji slot you want to change:"
        "</blockquote>"
    )
    markup = InlineKeyboardMarkup()
    for slot_key, slot_info in chunk:
        markup.row(pbtn(
            slot_info["label"],
            callback_data=f"ep_packs_{slot_key}_0",
            style="primary"
        ))
    nav = []
    if page > 0:
        nav.append(pbtn("⬅️ Prev", callback_data=f"ep_slots_{page - 1}", style="primary"))
    nav.append(pbtn(f"📄 {page + 1}/{total_pages}", callback_data=f"ep_slots_{page}", style="primary"))
    if page < total_pages - 1:
        nav.append(pbtn("Next ➡️", callback_data=f"ep_slots_{page + 1}", style="primary"))
    if nav:
        markup.row(*nav)
    markup.row(
        pbtn("🔄 Reset ALL", callback_data="ep_reset_all", style="danger"),
        pbtn("🏠 Main Menu", callback_data="main_menu", style="primary"),
        pbtn("❌ Close", callback_data="close_message", style="danger")
    )
    return text, markup

def build_ep_pack_list(slot_key: str, page: int = 0):
    """Returns (text, markup) for pack selector for a given slot."""
    slot = _SLOT_DICT.get(slot_key)
    if not slot:
        return "⚠️ Invalid slot.", InlineKeyboardMarkup()
    cur_id, cur_fb = _ep_current_pair(slot_key)
    cur_tag = f'<tg-emoji emoji-id="{cur_id}">{cur_fb}</tg-emoji>' if cur_id else "ℹ️"
    total = len(PACK_CATALOG)
    per_page = 8
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    chunk = PACK_CATALOG[start: start + per_page]

    text = (
        f"✨ <b>SELECT PACK</b>  —  <i>{esc(slot['label'])}</i>\n"
        f"{HUB_DIVIDER}\n\n"
        "<blockquote>"
        f"📌 <b>Current Icon:</b> {cur_tag}\n\n"
        "👉 Choose which pack to browse:"
        "</blockquote>"
    )
    markup = InlineKeyboardMarkup()
    for idx, (_pack_name, pack_title) in enumerate(chunk):
        abs_idx = start + idx
        markup.row(pbtn(
            f"📦 [{abs_idx + 1}] {pack_title}",
            callback_data=f"ep_grid_{slot_key}_{abs_idx}_0",
            style="primary"
        ))
    nav = []
    if page > 0:
        nav.append(pbtn("⬅️ Prev", callback_data=f"ep_packs_{slot_key}_{page - 1}", style="primary"))
    nav.append(pbtn(f"📄 {page + 1}/{total_pages}", callback_data=f"ep_packs_{slot_key}_{page}", style="primary"))
    if page < total_pages - 1:
        nav.append(pbtn("Next ➡️", callback_data=f"ep_packs_{slot_key}_{page + 1}", style="primary"))
    if nav:
        markup.row(*nav)
    markup.row(
        pbtn("⬅️ Back to Slots", callback_data="ep_slots_0", style="primary"),
        pbtn("❌ Close", callback_data="close_message", style="danger")
    )
    return text, markup

def build_ep_emoji_grid(slot_key: str, pack_idx: int, page: int = 0):
    """Returns (text, markup) for emoji grid from a pack page."""
    slot = _SLOT_DICT.get(slot_key)
    if not slot or pack_idx < 0 or pack_idx >= len(PACK_CATALOG):
        return "⚠️ Invalid selection.", InlineKeyboardMarkup()
    pack_name, pack_title = PACK_CATALOG[pack_idx]
    emojis = fetch_pack_emojis(pack_name)
    total = len(emojis)
    total_pages = max(1, (total + _EP_GRID_PER_PAGE - 1) // _EP_GRID_PER_PAGE)
    page = max(0, min(page, total_pages - 1))
    start = page * _EP_GRID_PER_PAGE
    chunk = emojis[start: start + _EP_GRID_PER_PAGE]

    cur_id = _ep_current(slot_key)
    hint = "👉 Tap any emoji below to apply it immediately:" if total else "⚠️ Could not load emojis for this pack right now. Please tap Back and retry."
    text = (
        f"✨ <b>SELECT EMOJI</b>\n"
        f"<i>{esc(slot['label'])}</i>  ←  📦 <i>{esc(pack_title)}</i>\n"
        f"{HUB_DIVIDER}\n\n"
        "<blockquote>"
        f"📊 <b>Pack:</b> <code>{total}</code> emojis  |  "
        f"📄 Page <code>{page + 1}/{total_pages}</code>\n\n"
        f"{hint}"
        "</blockquote>"
    )
    markup = InlineKeyboardMarkup()
    row_size = 5
    for i in range(0, len(chunk), row_size):
        row_btns = []
        for emoji_id, _alt in chunk[i:i + row_size]:
            cb = f"ep_apply_{slot_key}_{emoji_id}_{pack_idx}"
            if len(cb) > 64:
                cb = f"ep_apply_{slot_key}_{emoji_id}"
            is_sel = emoji_id == cur_id
            row_btns.append(InlineKeyboardButton(
                text="✓" if is_sel else "•",
                callback_data=cb,
                icon_custom_emoji_id=emoji_id,
                style="success" if is_sel else "primary"
            ))
        markup.row(*row_btns)
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(pbtn("⬅️", callback_data=f"ep_grid_{slot_key}_{pack_idx}_{page - 1}", style="primary"))
        nav.append(pbtn(f"📄 {page + 1}/{total_pages}", callback_data=f"ep_grid_{slot_key}_{pack_idx}_{page}", style="primary"))
        if page < total_pages - 1:
            nav.append(pbtn("➡️", callback_data=f"ep_grid_{slot_key}_{pack_idx}_{page + 1}", style="primary"))
        markup.row(*nav)
    markup.row(
        pbtn("⬅️ Back to Packs", callback_data=f"ep_packs_{slot_key}_0", style="primary"),
        pbtn("🏠 All Slots", callback_data="ep_slots_0", style="primary")
    )
    return text, markup
_EMOJI_STRIP_RE = re.compile(_EMOJI_ALT_PATTERN)
_PREMIUM_EMOJI_RE = re.compile(
    rf"<tg-emoji\b[^>]*>.*?</tg-emoji>|<code\b[^>]*>.*?</code>|<pre\b[^>]*>.*?</pre>|<[^>]+>|({_EMOJI_ALT_PATTERN})",
    re.DOTALL,
)
_LEADING_EMOJI_RE = re.compile(rf"^({_EMOJI_ALT_PATTERN})")
_TRAILING_EMOJI_RE = re.compile(rf"\s+({_EMOJI_ALT_PATTERN})$")

def apply_premium_emojis(text):
    """Upgrades UI emojis in HTML text to Telegram Premium <tg-emoji> tags idempotently."""
    if not text or not isinstance(text, str):
        return text
    def _repl(match):
        em = match.group(1)
        if not em:
            return match.group(0)
        cid, fb = PREMIUM_EMOJI_MAP[em]
        return f'<tg-emoji emoji-id="{cid}">{fb}</tg-emoji>'
    return _PREMIUM_EMOJI_RE.sub(_repl, text)

def pbtn(text, **kwargs):
    """Creates an InlineKeyboardButton with Telegram Premium icon_custom_emoji_id."""
    s = str(text or "")
    icon_id = kwargs.pop("icon_custom_emoji_id", None)
    if not icon_id:
        stripped = s.lstrip()
        matched = _LEADING_EMOJI_RE.match(stripped)
        if matched:
            first_em = matched.group(1)
            icon_id = PREMIUM_EMOJI_MAP[first_em][0]
            rest = stripped[matched.end():].lstrip()
            while True:
                m2 = _LEADING_EMOJI_RE.match(rest)
                if not m2:
                    break
                rest = rest[m2.end():].lstrip()
            s = rest or first_em
        else:
            t_matched = _TRAILING_EMOJI_RE.search(s.rstrip())
            if t_matched:
                icon_id = PREMIUM_EMOJI_MAP[t_matched.group(1)][0]
                s = s.rstrip()[:t_matched.start()].rstrip() or t_matched.group(1)
    return InlineKeyboardButton(s, icon_custom_emoji_id=icon_id, **kwargs)

def ui_send(chat_id, text, **kwargs):
    """Sends a message with 429/403 safety, upgrading HTML emojis to Telegram Premium <tg-emoji>."""
    parse_mode = kwargs.get("parse_mode", "HTML")
    if parse_mode is not None and isinstance(text, str):
        text = apply_premium_emojis(text)
    return safe_telegram_call(bot.send_message, chat_id, text, user_id=chat_id, **kwargs)

def ui_edit(text, chat_id, message_id, **kwargs):
    """Edits a message with 429/403 safety, upgrading HTML emojis to Telegram Premium <tg-emoji>."""
    parse_mode = kwargs.get("parse_mode", "HTML")
    if parse_mode is not None and isinstance(text, str):
        text = apply_premium_emojis(text)
    try:
        return safe_telegram_call(bot.edit_message_text, text, chat_id, message_id, user_id=chat_id, **kwargs)
    except ApiTelegramException as e:
        if "message is not modified" in str(e).lower():
            return None
        raise

def ui_answer(call_id, text="", show_alert=False):
    """Answers a callback query cleanly without plain Unicode emojis or crashing on expired queries."""
    clean = str(text or "")
    if clean:
        clean = _EMOJI_STRIP_RE.sub("", clean)
        clean = re.sub(r"\s{2,}", " ", clean).strip()
    try:
        return bot.answer_callback_query(call_id, clean, show_alert=show_alert)
    except ApiTelegramException as e:
        desc = str(e).lower()
        if "query is too old" in desc or "query id is invalid" in desc:
            return None
        logger.warning("answer_callback_query error: %s", e)
        return None

# Single source of truth for registered commands and Coin Store packages
BOT_COMMANDS = [
    BotCommand("start", "Main Menu & Dashboard"),
    BotCommand("claim", "Claim Daily Coins, Spins & Rewards"),
    BotCommand("balance", "Check Balance, Data & Minutes"),
    BotCommand("data", "Internet Data Balance"),
    BotCommand("minute", "Voice Minutes Balance"),
    BotCommand("coins", "Coins Balance & Free MB Store"),
    BotCommand("buy", "Exchange Coins for Free MB"),
    BotCommand("autoclaim", "Auto-Claim Schedule & Settings"),
    BotCommand("refer", f"Referral Link & {SUBSCRIPTION_DAYS}-Day Plan"),
    BotCommand("login", "Login with Ryze Number"),
    BotCommand("logout", "Logout Account"),
]

COIN_PACKS = [
    ("103", "COINRYZEMB_103", 339000.0, "100 MB", "7 Days", "৭ দিন"),
    ("102", "COINRYZE1GB_102", 839000.0, "1 GB", "3 Days", "৩ দিন"),
    ("105", "COINRYZE2GB_105", 1182000.0, "2 GB", "3 Days", "৩ দিন"),
    ("106", "COINRYZE5GB_106", 1524000.0, "5 GB", "3 Days", "৩ দিন"),
]
COIN_PACK_MAP = {p[0]: p for p in COIN_PACKS}

AUTO_CLAIM_PRESETS = [
    ("00:02", "🌙 12:02 AM (00:02)", "🌙 রাত ১২:০২ (00:02)"),
    ("06:00", "🌅 06:00 AM (06:00)", "🌅 সকাল ৬:০০ (06:00)"),
    ("09:00", "☀️ 09:00 AM (09:00)", "☀️ সকাল ৯:০০ (09:00)"),
    ("12:00", "🕛 12:00 PM (12:00)", "🕛 দুপুর ১২:০০ (12:00)"),
    ("15:00", "🕒 03:00 PM (15:00)", "🕒 বিকাল ৩:০০ (15:00)"),
    ("18:00", "🌆 06:00 PM (18:00)", "🌆 সন্ধ্যা ৬:০০ (18:00)"),
    ("21:00", "🌃 09:00 PM (21:00)", "🌃 রাত ৯:০০ (21:00)"),
    ("23:00", "🌙 11:00 PM (23:00)", "🌙 রাত ১১:০০ (23:00)"),
]

def to_bn_digits(val):
    return str(val).translate(_BN_DIGITS)

def get_user_lang(user):
    if isinstance(user, dict) and user.get("language") == "bn":
        return "bn"
    return "en"

def L(lang, en_text, bn_text):
    return bn_text if lang == "bn" else en_text

def _format_time_period(h, lang):
    if lang == "bn":
        if h < 5 or h >= 20:
            return "রাত"
        if h < 12:
            return "সকাল"
        if h < 15:
            return "দুপুর"
        if h < 18:
            return "বিকাল"
        return "সন্ধ্যা"
    if h < 6 or h >= 20:
        return "Night"
    if h < 11:
        return "Morning"
    if h < 15:
        return "Noon"
    return "Afternoon"

def _parse_hhmm(raw_time):
    t_str = (raw_time or "00:02").strip()
    parts = t_str.split(":")
    h = int(parts[0])
    m = int(parts[1]) if len(parts) > 1 else 0
    return t_str, h, m

def format_time_human(raw_time, lang="en"):
    try:
        t_str, h, m = _parse_hhmm(raw_time)
        ampm = "AM" if h < 12 else "PM"
        h12 = h % 12 or 12
        period = _format_time_period(h, lang)
        if lang == "bn":
            return f"{period} {to_bn_digits(f'{h12}:{m:02d}')} ({esc(t_str)} BST)"
        return f"{period} {h12}:{m:02d} {ampm} ({esc(t_str)} BST)"
    except Exception:
        return f"{esc((raw_time or '00:02').strip())} BST"

def format_schedule_compact(raw_time, lang="en"):
    try:
        t_str, h, m = _parse_hhmm(raw_time)
        ampm = "AM" if h < 12 else "PM"
        h12 = h % 12 or 12
        if lang == "bn":
            return f"{_format_time_period(h, 'bn')} {to_bn_digits(f'{h12}:{m:02d}')} BST"
        return f"{h12:02d}:{m:02d} {ampm} BST"
    except Exception:
        return f"{esc((raw_time or '00:02').strip())} BST"

def build_header(title_en, title_bn, lang="en"):
    title = L(lang, title_en, title_bn)
    return f"{title}\n{HUB_DIVIDER}\n"

def render_view(chat_id, text, reply_markup=None, message_id=None, reply_to_message_id=None):
    """Edits the current message cleanly; sends a new message only when editing is unavailable."""
    text = apply_premium_emojis(text)
    if message_id:
        try:
            res = safe_telegram_call(
                bot.edit_message_text,
                text,
                chat_id,
                message_id,
                reply_markup=reply_markup,
                user_id=chat_id,
                raise_on_other=True,
            )
            if res is None:
                return None
            return message_id
        except Exception as e:
            if "message is not modified" in str(e).lower():
                return message_id
    sent = safe_telegram_call(
        bot.send_message,
        chat_id,
        text,
        reply_markup=reply_markup,
        reply_to_message_id=reply_to_message_id,
        user_id=chat_id,
        raise_on_other=False,
    )
    return getattr(sent, "message_id", None) if sent else None

def add_footer_buttons(markup, lang="en", include_home=True, include_close=True, back_callback=None, back_label=None):
    row = []
    if back_callback:
        row.append(pbtn(back_label or L(lang, "⬅️ Back", "⬅️ ফিরে যান"), callback_data=back_callback, style="primary"))
    if include_home:
        row.append(pbtn(L(lang, "🏠 Main Menu", "🏠 মূল মেনু"), callback_data="main_menu", style="primary"))
    if include_close:
        row.append(pbtn(L(lang, "❌ Close", "❌ বন্ধ করুন"), callback_data="close_message", style="danger"))
    if row:
        markup.row(*row)

# ================= FLASK & KEEP-ALIVE =================
@app.route("/")
def health_check():
    return "✅ Ryze Telegram Bot is running 24/7 on VPS!"

@app.route("/health")
def health_json():
    """Returns JSON health & runtime metrics for monitoring."""
    stats = {
        "status": "ok",
        "uptime_seconds": int(time.time() - _BOT_START_TIME),
        "registered_users": 0,
        "logged_in_users": 0,
        "active_sim_accounts": 0,
        "auto_claim_enabled": 0,
        "blocked_users": 0,
    }
    http_code = 200
    try:
        with closing(get_db_connection()) as conn:
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM users")
            stats["registered_users"] = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM users WHERE msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != ''")
            stats["logged_in_users"] = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM sim_accounts WHERE msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != ''")
            stats["active_sim_accounts"] = c.fetchone()[0]
            c.execute(
                "SELECT COUNT(*) FROM sim_accounts s JOIN users u ON s.user_id = u.user_id "
                "WHERE s.msisdn IS NOT NULL AND s.msisdn != '' AND s.access_token IS NOT NULL AND s.access_token != '' "
                "AND COALESCE(s.auto_claim, 1) != 0 AND COALESCE(u.bot_blocked, 0) = 0"
            )
            stats["auto_claim_enabled"] = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM users WHERE bot_blocked = 1")
            stats["blocked_users"] = c.fetchone()[0]
    except Exception as e:
        stats["status"] = "degraded"
        stats["db_error"] = str(e)
        http_code = 500
    with _METRICS_LOCK:
        stats.update(_BOT_METRICS)
    return jsonify(stats), http_code

def run_flask():
    # Bind to FLASK_HOST (default localhost; set 0.0.0.0 only if exposing HTTP)
    flask_host = os.environ.get("FLASK_HOST", "127.0.0.1").strip() or "127.0.0.1"
    server = make_server(flask_host, PORT, app, threaded=True)
    server.serve_forever()

# ================= DATABASE (MULTI-USER SESSIONS) =================
DATA_DIR = os.environ.get("DATA_DIR", BASE_DIR).strip() or BASE_DIR
os.makedirs(DATA_DIR, exist_ok=True)
DB_FILE = os.path.join(DATA_DIR, "ryze_users.db")
BACKUP_FILE = os.path.join(DATA_DIR, "users_backup.json")

_BACKUP_LOCK = threading.Lock()
_BACKUP_CACHE = None
_BACKUP_DIRTY = False

MAX_SIMS_PER_USER = 1
_SIM_SHARED_FIELDS = (
    "access_token", "refresh_token", "expires_at", "device_id",
    "auto_claim", "last_auto_claim", "last_auto_slot", "claim_times",
    "streak_days", "total_claimed", "last_claim_date", "last_claim_coins",
    "current_coins", "login_date", "last_alert_tier", "last_token_refresh",
)

def _encrypt_user_record(u_data):
    """Returns a shallow copy with sensitive token fields encrypted for persistence."""
    rec = dict(u_data)
    for field in SENSITIVE_USER_FIELDS:
        if rec.get(field):
            rec[field] = encrypt_secret(rec[field])
    if isinstance(rec.get("sims"), list):
        rec["sims"] = [_encrypt_user_record(s) if isinstance(s, dict) else s for s in rec["sims"]]
    return rec

def _decrypt_user_record(u_data):
    """Returns a shallow copy with sensitive token fields decrypted for in-memory API use."""
    rec = dict(u_data)
    for field in SENSITIVE_USER_FIELDS:
        if rec.get(field):
            rec[field] = decrypt_secret(rec[field])
    if isinstance(rec.get("sims"), list):
        rec["sims"] = [_decrypt_user_record(s) if isinstance(s, dict) else s for s in rec["sims"]]
    return rec

def _ensure_private_file_mode(path):
    try:
        if os.path.exists(path):
            os.chmod(path, 0o600)
    except Exception:
        pass

def load_backup_users():
    global _BACKUP_CACHE
    with _BACKUP_LOCK:
        if _BACKUP_CACHE is not None:
            return dict(_BACKUP_CACHE)
        if os.path.exists(BACKUP_FILE):
            try:
                with open(BACKUP_FILE, "r", encoding="utf-8") as f:
                    _BACKUP_CACHE = json.load(f)
                    return dict(_BACKUP_CACHE)
            except Exception:
                pass
        _BACKUP_CACHE = {}
        return dict(_BACKUP_CACHE)

def save_backup_user(user_id, u_data):
    """Instantly updates in-memory backup cache (with encrypted tokens) without blocking disk I/O."""
    global _BACKUP_CACHE, _BACKUP_DIRTY
    encrypted = _encrypt_user_record(u_data)
    with _BACKUP_LOCK:
        if _BACKUP_CACHE is None:
            if os.path.exists(BACKUP_FILE):
                try:
                    with open(BACKUP_FILE, "r", encoding="utf-8") as f:
                        _BACKUP_CACHE = json.load(f)
                except Exception:
                    _BACKUP_CACHE = {}
            else:
                _BACKUP_CACHE = {}
        uid_key = str(user_id)
        if "sims" not in encrypted and isinstance(_BACKUP_CACHE.get(uid_key), dict) and "sims" in _BACKUP_CACHE[uid_key]:
            encrypted["sims"] = _BACKUP_CACHE[uid_key]["sims"]
        _BACKUP_CACHE[uid_key] = encrypted
        _BACKUP_DIRTY = True

def _sync_backup_sims(user_id, sims_list):
    """Updates secondary/multi-SIM array inside users_backup.json cache for user_id."""
    global _BACKUP_CACHE, _BACKUP_DIRTY
    enc_sims = [_encrypt_user_record(s) for s in (sims_list or []) if isinstance(s, dict)]
    with _BACKUP_LOCK:
        if _BACKUP_CACHE is None:
            if os.path.exists(BACKUP_FILE):
                try:
                    with open(BACKUP_FILE, "r", encoding="utf-8") as f:
                        _BACKUP_CACHE = json.load(f)
                except Exception:
                    _BACKUP_CACHE = {}
            else:
                _BACKUP_CACHE = {}
        uid_key = str(user_id)
        rec = _BACKUP_CACHE.get(uid_key)
        if isinstance(rec, dict):
            rec["sims"] = enc_sims
            _BACKUP_DIRTY = True

def flush_backup_to_disk_now():
    """Safely and atomically flushes in-memory backup cache to users_backup.json with 0600 mode."""
    global _BACKUP_DIRTY
    with _BACKUP_LOCK:
        if not _BACKUP_DIRTY or _BACKUP_CACHE is None:
            return
        try:
            temp_file = BACKUP_FILE + ".tmp"
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(_BACKUP_CACHE, f, indent=2)
            _ensure_private_file_mode(temp_file)
            os.replace(temp_file, BACKUP_FILE)
            _BACKUP_DIRTY = False
        except Exception as e:
            logger.error("flush_backup_to_disk_now error: %s", e)

import atexit
atexit.register(flush_backup_to_disk_now)

def backup_flusher_worker():
    """Background worker that flushes dirty backup cache to disk every 30 seconds."""
    while True:
        time.sleep(30)
        try:
            flush_backup_to_disk_now()
        except Exception:
            pass

def get_db_connection():
    """Creates a fast, concurrency-optimized SQLite connection."""
    conn = sqlite3.connect(DB_FILE, timeout=30)
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    return conn

def create_sqlite_backup_snapshot():
    """Creates a WAL-consistent temporary copy of ryze_users.db for safe export."""
    fd, tmp_path = tempfile.mkstemp(prefix="ryze_backup_", suffix=".db")
    os.close(fd)
    _ensure_private_file_mode(tmp_path)
    src = get_db_connection()
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return tmp_path

def _row_to_user_dict(row):
    lang_val = row[22] if len(row) > 22 and row[22] in ("en", "bn") else "en"
    raw = {
        "user_id": row[0],
        "msisdn": row[1],
        "otp_token": row[2],
        "access_token": row[3],
        "refresh_token": row[4],
        "expires_at": row[5],
        "device_id": row[6] or str(uuid.uuid4()),
        "state": row[7],
        "auto_claim": row[8] if row[8] is not None else 1,
        "last_auto_claim": row[9],
        "claim_times": row[10] or "00:02",
        "streak_days": row[11] or 0,
        "total_claimed": row[12] or 0,
        "last_claim_date": row[13] or "",
        "first_name": row[14] if len(row) > 14 else None,
        "username": row[15] if len(row) > 15 else None,
        "last_claim_coins": row[16] if len(row) > 16 else 0,
        "current_coins": row[17] if len(row) > 17 else 0,
        "login_date": row[18] if len(row) > 18 else None,
        "referred_by": row[19] if len(row) > 19 else None,
        "referral_count": row[20] if len(row) > 20 else 0,
        "notifications_muted": row[21] if len(row) > 21 else 0,
        "language": lang_val,
        "last_auto_slot": row[23] if len(row) > 23 else None,
        "bot_blocked": row[24] if len(row) > 24 and row[24] is not None else 0,
        "last_alert_tier": row[25] if len(row) > 25 and row[25] is not None else 0,
        "last_token_refresh": row[26] if len(row) > 26 and row[26] is not None else 0,
        "referral_verified": row[27] if len(row) > 27 and row[27] is not None else 0,
        "referrals_consumed": row[28] if len(row) > 28 and row[28] is not None else 0,
        "sub_expires_at": row[29] if len(row) > 29 and row[29] is not None else 0,
        "admin_approved": row[30] if len(row) > 30 and row[30] is not None else 0,
    }
    return _decrypt_user_record(raw)

_SIM_COLUMNS = (
    "user_id, msisdn, label, access_token, refresh_token, expires_at, device_id, "
    "auto_claim, last_auto_claim, last_auto_slot, claim_times, streak_days, total_claimed, "
    "last_claim_date, last_claim_coins, current_coins, login_date, last_alert_tier, last_token_refresh"
)

def _row_to_sim_dict(row):
    raw = {
        "user_id": row[0],
        "msisdn": row[1],
        "label": row[2],
        "access_token": row[3],
        "refresh_token": row[4],
        "expires_at": row[5],
        "device_id": row[6] or str(uuid.uuid4()),
        "auto_claim": row[7] if row[7] is not None else 1,
        "last_auto_claim": row[8],
        "last_auto_slot": row[9],
        "claim_times": row[10] or "00:02",
        "streak_days": row[11] or 0,
        "total_claimed": row[12] or 0,
        "last_claim_date": row[13] or "",
        "last_claim_coins": row[14] or 0,
        "current_coins": row[15] or 0,
        "login_date": row[16],
        "last_alert_tier": row[17] if len(row) > 17 and row[17] is not None else 0,
        "last_token_refresh": row[18] if len(row) > 18 and row[18] is not None else 0,
    }
    return _decrypt_user_record(raw)

def migrate_plaintext_tokens():
    """Upgrades any legacy plaintext tokens in SQLite and JSON backup to enc:v1: ciphertext."""
    global _BACKUP_DIRTY
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute("SELECT user_id, otp_token, access_token, refresh_token FROM users")
        updates = []
        for uid, otp_tok, acc_tok, ref_tok in c.fetchall():
            if any(val and not str(val).startswith(ENC_PREFIX) for val in (otp_tok, acc_tok, ref_tok)):
                updates.append((
                    encrypt_secret(otp_tok),
                    encrypt_secret(acc_tok),
                    encrypt_secret(ref_tok),
                    uid
                ))
        if updates:
            c.executemany(
                "UPDATE users SET otp_token = ?, access_token = ?, refresh_token = ? WHERE user_id = ?",
                updates
            )
            conn.commit()
            logger.info("Encrypted %d legacy plaintext token row(s) in users.", len(updates))

        c.execute("SELECT user_id, msisdn, access_token, refresh_token FROM sim_accounts")
        sim_updates = []
        for uid, msisdn, acc_tok, ref_tok in c.fetchall():
            if any(val and not str(val).startswith(ENC_PREFIX) for val in (acc_tok, ref_tok)):
                sim_updates.append((encrypt_secret(acc_tok), encrypt_secret(ref_tok), uid, msisdn))
        if sim_updates:
            c.executemany(
                "UPDATE sim_accounts SET access_token = ?, refresh_token = ? WHERE user_id = ? AND msisdn = ?",
                sim_updates
            )
            conn.commit()
            logger.info("Encrypted %d plaintext token row(s) in sim_accounts.", len(sim_updates))

    load_backup_users()
    with _BACKUP_LOCK:
        if _BACKUP_CACHE:
            json_changed = False
            for _uid_str, u_rec in list(_BACKUP_CACHE.items()):
                if not isinstance(u_rec, dict):
                    continue
                for field in SENSITIVE_USER_FIELDS:
                    val = u_rec.get(field)
                    if val and not str(val).startswith(ENC_PREFIX):
                        u_rec[field] = encrypt_secret(val)
                        json_changed = True
                for s_rec in u_rec.get("sims") or []:
                    if isinstance(s_rec, dict):
                        for field in SENSITIVE_USER_FIELDS:
                            val = s_rec.get(field)
                            if val and not str(val).startswith(ENC_PREFIX):
                                s_rec[field] = encrypt_secret(val)
                                json_changed = True
            if json_changed:
                _BACKUP_DIRTY = True
    flush_backup_to_disk_now()

_USER_COLUMNS = (
    "user_id, msisdn, otp_token, access_token, refresh_token, expires_at, "
    "device_id, state, auto_claim, last_auto_claim, claim_times, "
    "streak_days, total_claimed, last_claim_date, "
    "first_name, username, last_claim_coins, current_coins, login_date, "
    "referred_by, referral_count, notifications_muted, language, "
    "last_auto_slot, bot_blocked, last_alert_tier, last_token_refresh, "
    "referral_verified, referrals_consumed, sub_expires_at, admin_approved"
)

def init_db():
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute("PRAGMA journal_mode=WAL;")
        c.execute("PRAGMA synchronous=NORMAL;")
        c.execute("PRAGMA busy_timeout=30000;")
        c.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                msisdn TEXT,
                otp_token TEXT,
                access_token TEXT,
                refresh_token TEXT,
                expires_at INTEGER,
                device_id TEXT,
                state TEXT,
                auto_claim INTEGER DEFAULT 1,
                last_auto_claim TEXT,
                claim_times TEXT DEFAULT '00:02',
                streak_days INTEGER DEFAULT 0,
                total_claimed INTEGER DEFAULT 0,
                last_claim_date TEXT,
                first_name TEXT,
                username TEXT,
                last_claim_coins INTEGER DEFAULT 0,
                current_coins INTEGER DEFAULT 0,
                login_date TEXT,
                referred_by INTEGER,
                referral_count INTEGER DEFAULT 0,
                notifications_muted INTEGER DEFAULT 0,
                language TEXT DEFAULT 'en',
                last_auto_slot TEXT,
                bot_blocked INTEGER DEFAULT 0,
                last_alert_tier INTEGER DEFAULT 0,
                last_token_refresh INTEGER DEFAULT 0,
                referral_verified INTEGER DEFAULT 0,
                referrals_consumed INTEGER DEFAULT 0,
                sub_expires_at INTEGER DEFAULT 0,
                admin_approved INTEGER DEFAULT 0
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS sim_accounts (
                user_id INTEGER NOT NULL,
                msisdn TEXT NOT NULL,
                label TEXT,
                access_token TEXT,
                refresh_token TEXT,
                expires_at INTEGER,
                device_id TEXT,
                auto_claim INTEGER DEFAULT 1,
                last_auto_claim TEXT,
                last_auto_slot TEXT,
                claim_times TEXT DEFAULT '00:02',
                streak_days INTEGER DEFAULT 0,
                total_claimed INTEGER DEFAULT 0,
                last_claim_date TEXT,
                last_claim_coins INTEGER DEFAULT 0,
                current_coins INTEGER DEFAULT 0,
                login_date TEXT,
                last_alert_tier INTEGER DEFAULT 0,
                last_token_refresh INTEGER DEFAULT 0,
                PRIMARY KEY (user_id, msisdn)
            )
        """)
        conn.commit()
        for col_sql in [
            "ALTER TABLE users ADD COLUMN auto_claim INTEGER DEFAULT 1",
            "ALTER TABLE users ADD COLUMN last_auto_claim TEXT",
            "ALTER TABLE users ADD COLUMN claim_times TEXT DEFAULT '00:02'",
            "ALTER TABLE users ADD COLUMN streak_days INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN total_claimed INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN last_claim_date TEXT",
            "ALTER TABLE users ADD COLUMN first_name TEXT",
            "ALTER TABLE users ADD COLUMN username TEXT",
            "ALTER TABLE users ADD COLUMN last_claim_coins INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN current_coins INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN login_date TEXT",
            "ALTER TABLE users ADD COLUMN referred_by INTEGER",
            "ALTER TABLE users ADD COLUMN referral_count INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN notifications_muted INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN language TEXT DEFAULT 'en'",
            "ALTER TABLE users ADD COLUMN last_auto_slot TEXT",
            "ALTER TABLE users ADD COLUMN bot_blocked INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN last_alert_tier INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN last_token_refresh INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN referral_verified INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN referrals_consumed INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN sub_expires_at INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN admin_approved INTEGER DEFAULT 0",
        ]:
            try:
                c.execute(col_sql)
            except Exception:
                pass
        conn.commit()

        # Restore from backup JSON if DB is fresh
        c.execute("SELECT COUNT(*) FROM users")
        count = c.fetchone()[0]
        if count == 0:
            backups = load_backup_users()
            for _uid_str, u in backups.items():
                try:
                    enc_u = _encrypt_user_record(u)
                    c.execute(f"""
                        INSERT OR REPLACE INTO users ({_USER_COLUMNS})
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        int(enc_u["user_id"]), enc_u.get("msisdn"), enc_u.get("otp_token"), enc_u.get("access_token"),
                        enc_u.get("refresh_token"), enc_u.get("expires_at"), enc_u.get("device_id"), enc_u.get("state"),
                        enc_u.get("auto_claim", 1), enc_u.get("last_auto_claim"), enc_u.get("claim_times", "00:02"),
                        enc_u.get("streak_days", 0), enc_u.get("total_claimed", 0), enc_u.get("last_claim_date"),
                        enc_u.get("first_name"), enc_u.get("username"), enc_u.get("last_claim_coins", 0),
                        enc_u.get("current_coins", 0), enc_u.get("login_date"),
                        enc_u.get("referred_by"), enc_u.get("referral_count", 0), enc_u.get("notifications_muted", 0),
                        enc_u.get("language") or "en",
                        enc_u.get("last_auto_slot"), enc_u.get("bot_blocked", 0),
                        enc_u.get("last_alert_tier", 0), enc_u.get("last_token_refresh", 0),
                        enc_u.get("referral_verified", 0), enc_u.get("referrals_consumed", 0), enc_u.get("sub_expires_at", 0),
                        enc_u.get("admin_approved", 0),
                    ))
                    for sim in enc_u.get("sims") or []:
                        if isinstance(sim, dict) and sim.get("msisdn"):
                            c.execute(f"""
                                INSERT OR REPLACE INTO sim_accounts ({_SIM_COLUMNS})
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """, (
                                int(enc_u["user_id"]), sim.get("msisdn"), sim.get("label"),
                                sim.get("access_token"), sim.get("refresh_token"), sim.get("expires_at"),
                                sim.get("device_id"), sim.get("auto_claim", 1), sim.get("last_auto_claim"),
                                sim.get("last_auto_slot"), sim.get("claim_times", "00:02"),
                                sim.get("streak_days", 0), sim.get("total_claimed", 0),
                                sim.get("last_claim_date"), sim.get("last_claim_coins", 0),
                                sim.get("current_coins", 0), sim.get("login_date"),
                                sim.get("last_alert_tier", 0), sim.get("last_token_refresh", 0),
                            ))
                except Exception:
                    pass
            conn.commit()

        # Backfill sim_accounts from existing logged-in users when missing
        c.execute(f"""
            SELECT {_USER_COLUMNS} FROM users
            WHERE msisdn IS NOT NULL AND msisdn != ''
              AND access_token IS NOT NULL AND access_token != ''
              AND NOT EXISTS (
                  SELECT 1 FROM sim_accounts s
                  WHERE s.user_id = users.user_id AND s.msisdn = users.msisdn
              )
        """)
        missing_rows = c.fetchall()
        for row in missing_rows:
            c.execute(f"""
                INSERT OR IGNORE INTO sim_accounts ({_SIM_COLUMNS})
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                row[0], row[1], None, row[3], row[4], row[5], row[6],
                row[8] if row[8] is not None else 1, row[9],
                row[23] if len(row) > 23 else None, row[10] or "00:02",
                row[11] or 0, row[12] or 0, row[13],
                row[16] if len(row) > 16 else 0, row[17] if len(row) > 17 else 0,
                row[18] if len(row) > 18 else None,
                row[25] if len(row) > 25 and row[25] is not None else 0,
                row[26] if len(row) > 26 and row[26] is not None else 0,
            ))
        if missing_rows:
            conn.commit()
            logger.info("Backfilled %d SIM account(s) into sim_accounts.", len(missing_rows))

        # Enforce strictly 1 active SIM per Telegram user (remove legacy secondary SIM rows)
        c.execute("""
            DELETE FROM sim_accounts
            WHERE EXISTS (
                SELECT 1 FROM users u
                WHERE u.user_id = sim_accounts.user_id
                  AND u.msisdn IS NOT NULL AND u.msisdn != ''
                  AND sim_accounts.msisdn != u.msisdn
            )
        """)
        if c.rowcount:
            conn.commit()
            logger.info("Pruned %d legacy secondary SIM account(s) for single-login mode.", c.rowcount)

        c.execute("SELECT user_id FROM users WHERE bot_blocked = 1")
        blocked_ids = [r[0] for r in c.fetchall()]
        with _BLOCKED_USERS_LOCK:
            _BLOCKED_USERS_CACHE.update(blocked_ids)

    _ensure_private_file_mode(DB_FILE)
    _ensure_private_file_mode(BACKUP_FILE)
    migrate_plaintext_tokens()

init_db()

def get_user(user_id):
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE user_id = ?", (user_id,))
        row = c.fetchone()
    if row:
        return _row_to_user_dict(row)
    return None

def get_user_sims(user_id, active_only=True):
    """Returns SIM accounts belonging to user_id, ordered with the active SIM first."""
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute(
            "SELECT msisdn, language, first_name, username, bot_blocked, notifications_muted, "
            "COALESCE(sub_expires_at, 0), COALESCE(admin_approved, 0) FROM users WHERE user_id = ?",
            (user_id,)
        )
        u_row = c.fetchone()
        active_msisdn = u_row[0] if u_row else None
        lang = u_row[1] if u_row and u_row[1] in ("en", "bn") else "en"
        where_extra = " AND access_token IS NOT NULL AND access_token != ''" if active_only else ""
        c.execute(
            f"SELECT {_SIM_COLUMNS} FROM sim_accounts WHERE user_id = ? AND msisdn IS NOT NULL AND msisdn != ''{where_extra} "
            "ORDER BY login_date DESC, msisdn ASC",
            (user_id,)
        )
        rows = c.fetchall()

    sims = []
    for row in rows:
        s = _row_to_sim_dict(row)
        s["language"] = lang
        s["first_name"] = u_row[2] if u_row else None
        s["username"] = u_row[3] if u_row else None
        s["bot_blocked"] = (u_row[4] or 0) if u_row else 0
        s["notifications_muted"] = (u_row[5] or 0) if u_row else 0
        s["sub_expires_at"] = (u_row[6] or 0) if u_row and len(u_row) > 6 else 0
        s["admin_approved"] = (u_row[7] or 0) if u_row and len(u_row) > 7 else 0
        s["is_active"] = bool(active_msisdn and s["msisdn"] == active_msisdn)
        s["is_secondary"] = bool(active_msisdn and s["msisdn"] != active_msisdn)
        sims.append(s)
    sims.sort(key=lambda item: (0 if item.get("is_active") else 1, item.get("msisdn") or ""))
    return sims

def get_all_logged_in_users():
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute(f"""
            SELECT {_USER_COLUMNS}
            FROM users
            WHERE msisdn IS NOT NULL AND msisdn != ''
              AND access_token IS NOT NULL AND access_token != ''
              AND COALESCE(auto_claim, 1) != 0
              AND COALESCE(bot_blocked, 0) = 0
        """)
        rows = c.fetchall()
    return [_row_to_user_dict(row) for row in rows]

def get_all_active_sim_accounts():
    """Returns active logged-in SIM accounts enriched with user profile and subscription fields."""
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute(f"""
            SELECT s.{_SIM_COLUMNS.replace(', ', ', s.')},
                   u.msisdn, u.language, u.first_name, u.username,
                   COALESCE(u.bot_blocked, 0), COALESCE(u.notifications_muted, 0),
                   COALESCE(u.sub_expires_at, 0), COALESCE(u.admin_approved, 0)
            FROM sim_accounts s
            JOIN users u ON s.user_id = u.user_id
            WHERE s.msisdn IS NOT NULL AND s.msisdn != ''
              AND s.access_token IS NOT NULL AND s.access_token != ''
              AND (u.msisdn IS NULL OR u.msisdn = '' OR s.msisdn = u.msisdn)
            ORDER BY s.user_id ASC, (CASE WHEN s.msisdn = u.msisdn THEN 0 ELSE 1 END), s.msisdn ASC
        """)
        rows = c.fetchall()

    result = []
    for row in rows:
        sim_part = row[:19]
        u_msisdn, u_lang, u_fn, u_un, u_blk, u_muted, u_sub_exp, u_adm_app = row[19:]
        s = _row_to_sim_dict(sim_part)
        s["language"] = u_lang if u_lang in ("en", "bn") else "en"
        s["first_name"] = u_fn
        s["username"] = u_un
        s["bot_blocked"] = u_blk
        s["notifications_muted"] = u_muted
        s["sub_expires_at"] = u_sub_exp
        s["admin_approved"] = u_adm_app
        s["is_active"] = bool(u_msisdn and s["msisdn"] == u_msisdn)
        s["is_secondary"] = bool(u_msisdn and s["msisdn"] != u_msisdn)
        result.append(s)
    return result

def get_unauthenticated_users():
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute("""
            SELECT user_id, first_name, last_auto_claim, language FROM users
            WHERE (msisdn IS NULL OR msisdn = '' OR access_token IS NULL OR access_token = '')
              AND (notifications_muted != 1 OR notifications_muted IS NULL)
              AND COALESCE(bot_blocked, 0) = 0
        """)
        rows = c.fetchall()
    return [
        {
            "user_id": r[0],
            "first_name": r[1],
            "last_auto_claim": r[2],
            "language": r[3] if len(r) > 3 and r[3] in ("en", "bn") else "en"
        }
        for r in rows
    ]

def _default_user_dict(user_id):
    return {
        "user_id": user_id,
        "msisdn": None,
        "otp_token": None,
        "access_token": None,
        "refresh_token": None,
        "expires_at": None,
        "device_id": str(uuid.uuid4()),
        "state": None,
        "auto_claim": 1,
        "last_auto_claim": None,
        "claim_times": "00:02",
        "streak_days": 0,
        "total_claimed": 0,
        "last_claim_date": None,
        "first_name": None,
        "username": None,
        "last_claim_coins": 0,
        "current_coins": 0,
        "login_date": None,
        "referred_by": None,
        "referral_count": 0,
        "notifications_muted": 0,
        "language": "en",
        "last_auto_slot": None,
        "bot_blocked": 0,
        "last_alert_tier": 0,
        "last_token_refresh": 0,
        "referral_verified": 0,
        "referrals_consumed": 0,
        "sub_expires_at": 0,
        "admin_approved": 0,
    }

def _read_sim_row_conn(conn, user_id, msisdn):
    c = conn.cursor()
    c.execute(f"SELECT {_SIM_COLUMNS} FROM sim_accounts WHERE user_id = ? AND msisdn = ?", (user_id, msisdn))
    r = c.fetchone()
    return _row_to_sim_dict(r) if r else None

def _write_sim_row_conn(conn, s_dict):
    enc_s = _encrypt_user_record(s_dict)
    conn.execute(f"""
        INSERT OR REPLACE INTO sim_accounts ({_SIM_COLUMNS})
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        enc_s["user_id"], enc_s["msisdn"], enc_s.get("label"),
        enc_s.get("access_token"), enc_s.get("refresh_token"), enc_s.get("expires_at"),
        enc_s.get("device_id") or str(uuid.uuid4()),
        enc_s.get("auto_claim", 1), enc_s.get("last_auto_claim"), enc_s.get("last_auto_slot"),
        enc_s.get("claim_times") or "00:02", enc_s.get("streak_days", 0), enc_s.get("total_claimed", 0),
        enc_s.get("last_claim_date"), enc_s.get("last_claim_coins", 0), enc_s.get("current_coins", 0),
        enc_s.get("login_date"), enc_s.get("last_alert_tier", 0), enc_s.get("last_token_refresh", 0),
    ))

def save_user(user_id, _sync_sim=True, **kwargs):
    with get_user_lock(user_id):
        with closing(get_db_connection()) as conn:
            c = conn.cursor()
            c.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE user_id = ?", (user_id,))
            existing_row = c.fetchone()
            u = _row_to_user_dict(existing_row) if existing_row else _default_user_dict(user_id)
            for k, v in kwargs.items():
                u[k] = v

            db_u = _encrypt_user_record(u)
            with conn:
                conn.execute(f"""
                    INSERT OR REPLACE INTO users ({_USER_COLUMNS})
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    db_u["user_id"], db_u["msisdn"], db_u["otp_token"], db_u["access_token"], db_u["refresh_token"], db_u["expires_at"],
                    db_u["device_id"], db_u["state"], db_u.get("auto_claim", 1), db_u.get("last_auto_claim"), db_u.get("claim_times", "00:02"),
                    db_u.get("streak_days", 0), db_u.get("total_claimed", 0), db_u.get("last_claim_date"),
                    db_u.get("first_name"), db_u.get("username"), db_u.get("last_claim_coins", 0), db_u.get("current_coins", 0), db_u.get("login_date"),
                    db_u.get("referred_by"), db_u.get("referral_count", 0), db_u.get("notifications_muted", 0),
                    db_u.get("language") or "en",
                    db_u.get("last_auto_slot"), db_u.get("bot_blocked", 0),
                    db_u.get("last_alert_tier", 0), db_u.get("last_token_refresh", 0),
                    db_u.get("referral_verified", 0), db_u.get("referrals_consumed", 0), db_u.get("sub_expires_at", 0),
                    db_u.get("admin_approved", 0),
                ))
                if _sync_sim and u.get("msisdn") and u.get("access_token"):
                    conn.execute("DELETE FROM sim_accounts WHERE user_id = ? AND msisdn != ?", (user_id, u["msisdn"]))
                    existing_sim = _read_sim_row_conn(conn, user_id, u["msisdn"]) or {
                        "user_id": user_id,
                        "msisdn": u["msisdn"],
                        "label": None,
                    }
                    for f in _SIM_SHARED_FIELDS:
                        existing_sim[f] = u.get(f)
                    _write_sim_row_conn(conn, existing_sim)
        save_backup_user(user_id, db_u)
        if _sync_sim and u.get("msisdn") and u.get("access_token"):
            _sync_backup_sims(user_id, get_user_sims(user_id, active_only=False))

def save_sim_account(user_id, msisdn, _sync_user=True, **kwargs):
    """Updates or inserts a specific SIM record in sim_accounts and syncs users if active."""
    if not msisdn:
        return save_user(user_id, _sync_sim=False, **kwargs)
    with get_user_lock(user_id):
        with closing(get_db_connection()) as conn:
            c = conn.cursor()
            s = _read_sim_row_conn(conn, user_id, msisdn) or {
                "user_id": user_id,
                "msisdn": msisdn,
                "label": None,
                "access_token": None,
                "refresh_token": None,
                "expires_at": None,
                "device_id": str(uuid.uuid4()),
                "auto_claim": 1,
                "last_auto_claim": None,
                "last_auto_slot": None,
                "claim_times": "00:02",
                "streak_days": 0,
                "total_claimed": 0,
                "last_claim_date": None,
                "last_claim_coins": 0,
                "current_coins": 0,
                "login_date": None,
                "last_alert_tier": 0,
                "last_token_refresh": 0,
            }
            for k, v in kwargs.items():
                if k in _SIM_SHARED_FIELDS or k == "label":
                    s[k] = v
            with conn:
                _write_sim_row_conn(conn, s)
            c.execute("SELECT msisdn FROM users WHERE user_id = ?", (user_id,))
            u_row = c.fetchone()
            is_active = bool(u_row and u_row[0] == msisdn)
        if _sync_user and is_active:
            user_updates = {k: v for k, v in kwargs.items() if k in _SIM_SHARED_FIELDS}
            if user_updates:
                save_user(user_id, _sync_sim=False, **user_updates)
        _sync_backup_sims(user_id, get_user_sims(user_id, active_only=False))

def switch_user_active_sim(user_id, target_msisdn):
    """Switches the user's active SIM in users table to another saved SIM in sim_accounts."""
    with get_user_lock(user_id):
        with closing(get_db_connection()) as conn:
            s = _read_sim_row_conn(conn, user_id, target_msisdn)
        if not s or not s.get("access_token"):
            return None
        updates = {f: s.get(f) for f in _SIM_SHARED_FIELDS}
        updates["msisdn"] = s["msisdn"]
        updates["state"] = None
        updates["otp_token"] = None
        save_user(user_id, _sync_sim=False, **updates)
        return get_user(user_id)

def update_sim_streak(user_id, msisdn, coins_gained):
    with get_user_lock(user_id):
        if msisdn:
            with closing(get_db_connection()) as conn:
                s = _read_sim_row_conn(conn, user_id, msisdn)
        else:
            s = None
        target = s or get_user(user_id)
        if not target:
            return 0, 0
        today_str = datetime.now(BST).strftime("%Y-%m-%d")
        last_date = target.get("last_claim_date")
        current_streak = target.get("streak_days") or 0

        if last_date == today_str:
            new_streak = max(current_streak, 1)
        elif last_date:
            yesterday_str = (datetime.now(BST) - timedelta(days=1)).strftime("%Y-%m-%d")
            if last_date == yesterday_str:
                new_streak = current_streak + 1
            else:
                new_streak = 1
        else:
            new_streak = 1

        new_total = (target.get("total_claimed") or 0) + (coins_gained or 0)
        if last_date == today_str and (coins_gained or 0) == 0:
            persist_last_coins = target.get("last_claim_coins") or 0
        else:
            persist_last_coins = coins_gained or 0
        if s:
            save_sim_account(
                user_id,
                msisdn,
                streak_days=new_streak,
                last_claim_date=today_str,
                total_claimed=new_total,
                last_claim_coins=persist_last_coins,
            )
        else:
            save_user(
                user_id,
                streak_days=new_streak,
                last_claim_date=today_str,
                total_claimed=new_total,
                last_claim_coins=persist_last_coins,
            )
        return new_streak, new_total

def update_user_streak(user_id, coins_gained):
    with get_user_lock(user_id):
        u = get_user(user_id)
        if not u:
            return 0, 0
        return update_sim_streak(user_id, u.get("msisdn"), coins_gained)

# ================= ADMIN REPORTING & ALERTS =================
def send_admin_alert(text, reply_markup=None):
    """Sends notification to Admin with fallback if HTML parsing fails."""
    if not ADMIN_ID:
        return
    try:
        ui_send(ADMIN_ID, text, reply_markup=reply_markup, parse_mode="HTML")
    except Exception as e:
        try:
            bot.send_message(ADMIN_ID, text, reply_markup=reply_markup, parse_mode=None)
        except Exception:
            print(f"[!] Admin notification failed for ID {ADMIN_ID}:", e)

def notify_admin_login(user, tg_user=None, coins_now=0, data_str="N/A", voice_bal=0):
    """Sends concise instant report to admin when any user connects their account."""
    if not ADMIN_ID:
        return
    try:
        raw_first = (tg_user.first_name if tg_user and tg_user.first_name else None) or user.get("first_name") or "User"
        first_name = html.escape(str(raw_first))
        raw_uname = tg_user.username if tg_user and tg_user.username else user.get("username")
        uname = f" (@{html.escape(str(raw_uname))})" if raw_uname else ""
        uid = user.get("user_id")
        
        # Count total logged in users
        try:
            with closing(get_db_connection()) as conn:
                c = conn.cursor()
                c.execute("SELECT COUNT(*) FROM users WHERE msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != ''")
                total_logged = c.fetchone()[0]
        except Exception:
            total_logged = len(get_all_logged_in_users())
            
        msg = (
            f"👤 User: <b>{first_name}</b>{uname} (<code>{uid}</code>) logged in successfully.\n\n"
            f"📊 Total logged-in users: <b>{total_logged}</b>"
        )
        send_admin_alert(msg)
    except Exception as e:
        print("[!] notify_admin_login error:", e)

def build_claim_summary_message(user, trigger_type, coins_gained, total_coins, streak_days, tg_user=None):
    """Builds the unified claim summary card shared between admin alerts and user claim views."""
    u = user or {}
    raw_first = (tg_user.first_name if tg_user and getattr(tg_user, "first_name", None) else None) or u.get("first_name") or "User"
    first_name = esc(raw_first)
    raw_uname = tg_user.username if tg_user and getattr(tg_user, "username", None) else u.get("username")
    uname = f" (@{esc(raw_uname)})" if raw_uname else ""
    uid = u.get("user_id")
    msisdn = esc(u.get("msisdn") or "N/A")

    t_lower = str(trigger_type or "").lower()
    claim_type = "Auto" if "auto" in t_lower else "Manual"
    gain_str = f"+{coins_gained:,} Coins"

    return (
        f"🎉 <b>User Coin Claimed!</b>\n"
        f"👤 <b>User:</b> {first_name}{uname} (<code>{uid}</code>)\n"
        f"📱 <b>SIM:</b> <code>{msisdn}</code>\n"
        f"🎁 <b>Gained:</b> <b>{gain_str}</b>\n"
        f"💰 <b>Total Balance:</b> <code>{total_coins:,} Coins</code>\n"
        f"🔥 <b>Streak:</b> <b>Day {streak_days}</b>\n"
        f"⚡ <b>Type:</b> {claim_type}"
    )

def notify_admin_claim(user, trigger_type, coins_gained, total_coins, streak_days, tg_user=None):
    """Sends concise instant report to admin whenever any user claims coins."""
    if not ADMIN_ID:
        return
    if coins_gained <= 0:
        return
    try:
        msg = build_claim_summary_message(user, trigger_type, coins_gained, total_coins, streak_days, tg_user=tg_user)
        send_admin_alert(msg)
    except Exception as e:
        print("[!] notify_admin_claim error:", e)

def notify_admin_exchange(user, pack_name, coins_cost, validity="3 Days", tg_user=None):
    """Sends concise instant report to admin when any user exchanges coins for data/MB."""
    if not ADMIN_ID:
        return
    try:
        raw_first = (tg_user.first_name if tg_user and tg_user.first_name else None) or user.get("first_name") or "User"
        first_name = esc(raw_first)
        raw_uname = tg_user.username if tg_user and tg_user.username else user.get("username")
        uname = f" (@{esc(raw_uname)})" if raw_uname else ""
        uid = user.get("user_id")
        
        msg = (
            f"👤 User: <b>{first_name}</b>{uname} (<code>{uid}</code>) exchanged <b>{coins_cost:,} Coins</b> for <b>{esc(pack_name)}</b> ({esc(validity)})."
        )
        send_admin_alert(msg)
    except Exception as e:
        print("[!] notify_admin_exchange error:", e)

def send_admin_batch_report(
    trigger_title,
    processed_count,
    success_count,
    failed_count,
    total_coins_batch,
    end_time_str,
    zero_coin_count=0,
    failed_users_summary=None,
    zero_users_summary=None,
):
    """Sends a consolidated master report to admin after an auto-claim batch completes."""
    total_reg = 0
    total_logged = 0
    total_sims = 0
    active_auto_sims = 0
    disabled_count = 0
    blocked_count = 0
    unauth_reminded = 0
    now_bst = datetime.now(BST)
    cur_date = now_bst.strftime("%Y-%m-%d")
    try:
        with closing(get_db_connection()) as conn:
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM users")
            total_reg = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM users WHERE msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != ''")
            total_logged = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM sim_accounts WHERE msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != ''")
            total_sims = c.fetchone()[0]
            c.execute(
                "SELECT COUNT(*) FROM sim_accounts s JOIN users u ON s.user_id = u.user_id "
                "WHERE s.msisdn IS NOT NULL AND s.msisdn != '' AND s.access_token IS NOT NULL AND s.access_token != '' "
                "AND COALESCE(s.auto_claim, 1) != 0 AND COALESCE(u.bot_blocked, 0) = 0"
            )
            active_auto_sims = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM sim_accounts WHERE auto_claim = 0 AND msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != ''")
            disabled_count = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM users WHERE bot_blocked = 1")
            blocked_count = c.fetchone()[0]
            c.execute("SELECT COUNT(*) FROM users WHERE last_auto_claim LIKE ?", (f"%{cur_date}_unauth_remind%",))
            unauth_reminded = c.fetchone()[0]
    except Exception as e:
        logger.warning("send_admin_batch_report DB metrics error: %s", e)

    success_pct = (success_count / processed_count * 100) if processed_count > 0 else 100.0
    earned_count = max(0, int(success_count) - int(zero_coin_count or 0))

    details_lines = []
    if failed_users_summary:
        shown_fail = [f"• {esc(x)}" for x in list(failed_users_summary)[:12]]
        if len(failed_users_summary) > 12:
            shown_fail.append(f"• <i>...and {len(failed_users_summary) - 12} more failed</i>")
        details_lines.append("⚠️ <b>Failed / Expired SIMs:</b>\n" + "\n".join(shown_fail))
    if zero_users_summary:
        shown_zero = [f"• {esc(x)}" for x in list(zero_users_summary)[:8]]
        if len(zero_users_summary) > 8:
            shown_zero.append(f"• <i>...and {len(zero_users_summary) - 8} more (0 spins left)</i>")
        details_lines.append("ℹ️ <b>Already Claimed (0 Coins):</b>\n" + "\n".join(shown_zero))
    details_block = ("\n\n" + "\n\n".join(details_lines)) if details_lines else ""

    report = (
        "<b>AUTO-CLAIM REPORT</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🕒 <b>Execution Run:</b> {esc(trigger_title)}\n"
        f"📅 <b>Completion Time:</b> <code>{esc(end_time_str)}</code>\n"
        f"📱 <b>Processed SIMs:</b> <code>{processed_count} SIMs</code>\n"
        f"✅ <b>Coins Claimed (&gt;0):</b> <code>{earned_count} SIMs</code>\n"
        f"ℹ️ <b>Already Claimed (0):</b> <code>{int(zero_coin_count or 0)} SIMs</code>\n"
        f"⚠️ <b>Failed / Expired:</b> <code>{failed_count} SIMs</code>\n"
        f"🪙 <b>Batch Coins Earned:</b> <code>+{total_coins_batch:,} Coins</code>\n"
        f"🎉 <b>Success Rate:</b> <code>{success_pct:.1f}%</code>\n\n"
        "📊 <b>System Overview:</b>\n"
        f"• Total Registered Users: <code>{total_reg} Users</code>\n"
        f"• Active Logged-In Users / SIMs: <code>{total_logged} Users / {total_sims} SIMs</code>\n"
        f"• Auto-Claim Active: <code>{active_auto_sims} SIMs</code>\n"
        f"• Auto-Claim Turned Off: <code>{disabled_count} SIMs</code>\n"
        f"• Bot-Blocked Users: <code>{blocked_count} Users</code>\n"
        f"• Unauth Reminders Sent: <code>{unauth_reminded} Users</code>"
        f"{details_block}"
    )
    markup = InlineKeyboardMarkup()
    markup.row(pbtn("❌ Close", callback_data="close_message", style="danger"))
    send_admin_alert(report, reply_markup=markup)

def build_admin_report_markup(page=0, total_pages=1):
    markup = InlineKeyboardMarkup(row_width=3)
    if total_pages > 1:
        nav_row = []
        if page > 0:
            nav_row.append(pbtn("⬅️ Prev", callback_data=f"admin_page_{page - 1}", style="primary"))
        nav_row.append(pbtn(f"📄 {page + 1}/{total_pages}", callback_data=f"admin_page_{page}", style="primary"))
        if page + 1 < total_pages:
            nav_row.append(pbtn("Next ➡️", callback_data=f"admin_page_{page + 1}", style="primary"))
        markup.row(*nav_row)
    markup.row(
        pbtn("🔄 Refresh", callback_data=f"admin_page_{page}", style="primary"),
        pbtn("⚡ Claim All", callback_data="admin_claim_all_users", style="primary"),
        pbtn("📦 Export", callback_data="admin_export_db", style="primary")
    )
    markup.row(
        pbtn("🏠 Home", callback_data="main_menu", style="primary"),
        pbtn("🎡 Emoji Picker", callback_data="ep_slots_0", style="primary"),
        pbtn("❌ Close", callback_data="close_message", style="danger")
    )
    return markup

def generate_admin_report_text(page=0, per_page=10):
    """Generates paginated Admin Dashboard summary text plus (clamped_page, total_pages)."""
    backups = load_backup_users()
    active_sims = get_all_active_sim_accounts()

    sim_counts = {}
    for s in active_sims:
        sim_counts[s["user_id"]] = sim_counts.get(s["user_id"], 0) + 1

    total_reg = len(backups)
    total_active_sims = len(active_sims)
    total_coins_collected = sum((u.get("total_claimed") or 0) for u in backups.values())
    now_str = datetime.now(BST).strftime("%I:%M:%S %p, %d %b %Y")

    users_list = [u for u in backups.values() if isinstance(u, dict)]
    users_list.sort(
        key=lambda u: (
            0 if u.get("access_token") else 1,
            -(u.get("total_claimed") or 0),
            int(u.get("user_id") or 0),
        )
    )
    total_pages = max(1, math.ceil(len(users_list) / per_page)) if users_list else 1
    page = max(0, min(int(page), total_pages - 1))
    start_idx = page * per_page
    page_items = users_list[start_idx : start_idx + per_page]

    text = (
        "📊 <b>Admin Dashboard & Control</b>\n\n"
        "<blockquote>"
        f"👥 <b>Total Users in DB:</b> <code>{total_reg}</code>\n"
        f"⚡ <b>Active SIM Sessions:</b> <code>{total_active_sims}</code>\n"
        f"🪙 <b>Total Coins Collected:</b> <code>{total_coins_collected:,} Coins</code>\n"
        f"🕒 <b>Report Time:</b> <code>{now_str} BST</code>"
        "</blockquote>\n\n"
        f"📋 <b>User Details & Coin Breakdown (Page {page + 1}/{total_pages}):</b>\n"
    )

    if not page_items:
        text += "<i>No users registered in system yet.</i>"
    else:
        for offset, u in enumerate(page_items):
            idx = start_idx + offset + 1
            uid = u.get("user_id")
            fname = esc(u.get("first_name") or "User")
            uname = f"@{esc(u.get('username'))}" if u.get("username") else "No @"
            phone = esc(u.get("msisdn") or "No SIM")
            s_cnt = sim_counts.get(uid, 0)
            sim_badge = f" [{s_cnt} SIMs]" if s_cnt > 1 else ""
            status = "Blocked" if u.get("bot_blocked") else ("Online" if u.get("access_token") else "Offline")
            coins = u.get("current_coins") or 0
            earned = u.get("total_claimed") or 0
            streak = u.get("streak_days") or 0
            last_run_raw = u.get("last_auto_claim") or "Never"
            if "," in str(last_run_raw):
                last_run_raw = str(last_run_raw).split(",")[-1].strip()
            last_run = esc(last_run_raw)

            text += (
                f"<blockquote>"
                f"<b>{idx}. {fname}</b> ({uname}) | <code>{uid}</code>\n"
                f"📱 <code>{phone}</code>{sim_badge} ({status})\n"
                f"🪙 <b>Balance:</b> <code>{coins:,}</code> | 🏆 <b>Earned:</b> <code>+{earned:,}</code>\n"
                f"🔥 <b>Streak:</b> <code>{streak}d</code> | ⏰ <b>Last:</b> <code>{last_run}</code>"
                f"</blockquote>\n"
            )
    text += "\n<i>💡 Tip: Use <code>/user &lt;id or 019...&gt;</code> for per-user controls.</i>"
    return text, page, total_pages

# ================= RYZE API CLIENT =================
BASE_URL = "https://ryzeapi.ryze.live"

def normalize_msisdn(msisdn):
    if not msisdn:
        return ""
    clean = "".join(filter(str.isdigit, str(msisdn)))
    if clean.startswith("880"):
        return clean
    elif clean.startswith("01"):
        return f"88{clean}"
    elif clean.startswith("1") and len(clean) == 10:
        return f"880{clean}"
    return clean

def get_ryze_headers(user=None):
    device_id = user["device_id"] if user and user.get("device_id") else str(uuid.uuid4())
    headers = {
        "User-Agent": "Ryze-release/android/2.18.0",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Language": "en",
        "X-Platform-Name": "android",
        "X-Version-Code": "218000",
        "X-Country-Code": "88",
        "X-Device-Id": device_id
    }
    if user and user.get("access_token"):
        headers["Authorization"] = f"Bearer {user['access_token']}"
    if user and user.get("msisdn"):
        full_msisdn = normalize_msisdn(user["msisdn"])
        headers["X-Msisdn"] = full_msisdn
        headers["X-user-id"] = full_msisdn
    return headers

def api_send_otp(user, msisdn):
    url = f"{BASE_URL}/api/v1/auth/send-otp"
    full_msisdn = normalize_msisdn(msisdn)
    payload = {"msisdn": full_msisdn, "country_code": "88"}
    hdr_user = {"device_id": (user or {}).get("device_id"), "msisdn": full_msisdn}
    headers = get_ryze_headers(hdr_user)
    headers["X-Country-Code"] = "88"
    try:
        r = api_post(url, json=payload, headers=headers, timeout=12)
        res = r.json()
        if not isinstance(res, dict):
            res = {"status": "error", "message": f"Unexpected response ({getattr(r, 'status_code', None)})"}
        if res.get("status") != "success":
            logger.warning("api_send_otp(***%s) non-success: http=%s body=%s", full_msisdn[-4:], getattr(r, "status_code", None), str(res)[:200])
        return res
    except Exception as e:
        logger.warning("api_send_otp(***%s) error: %s", full_msisdn[-4:], e)
        return {"status": "error", "message": str(e)}

def api_login_otp(user, otp, msisdn=None):
    url = f"{BASE_URL}/api/v1/auth/otp-login"
    raw_msisdn = msisdn or (user or {}).get("msisdn")
    full_msisdn = normalize_msisdn(raw_msisdn)
    payload = {
        "msisdn": full_msisdn,
        "country_code": "88",
        "otp": str(otp).strip(),
        "otp_token": user["otp_token"]
    }
    hdr_user = {"device_id": (user or {}).get("device_id"), "msisdn": full_msisdn}
    headers = get_ryze_headers(hdr_user)
    headers["X-Country-Code"] = "88"
    try:
        r = api_post(url, json=payload, headers=headers, timeout=12)
        res = r.json()
        return res if isinstance(res, dict) else {"status": "error", "message": f"HTTP {getattr(r, 'status_code', None)}"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

def is_auth_error(res):
    if not isinstance(res, dict):
        return False
    if res.get("status") in ["failed", "error"]:
        err = res.get("error")
        if isinstance(err, dict) and str(err.get("code") or "").upper() in ("AUTH_1002", "AUTH_1003"):
            return True
        msg = (str(res.get("message", "")) + " " + str(res.get("error", ""))).lower()
        if any(tok in msg for tok in ("token invalid", "invalid token", "token expired", "expired token", "unauthorized")):
            return True
    return False

def _get_latest_sim_snapshot(uid, target_msisdn):
    """Reads latest decrypted token row for (uid, target_msisdn) under user lock."""
    if target_msisdn:
        with closing(get_db_connection()) as conn:
            sim_row = _read_sim_row_conn(conn, uid, target_msisdn)
        if sim_row:
            return sim_row
    return get_user(uid)

def api_refresh_token(user):
    uid = user.get("user_id")
    if not uid:
        return {"status": "failed", "message": "Missing user_id"}
    target_msisdn = user.get("msisdn")
    with get_user_lock(uid):
        # Double-check latest stored tokens inside per-user lock to prevent concurrent refresh races
        latest = _get_latest_sim_snapshot(uid, target_msisdn)
        if latest and latest.get("access_token") and latest.get("access_token") != user.get("access_token"):
            user["access_token"] = latest["access_token"]
            user["refresh_token"] = latest.get("refresh_token")
            user["expires_at"] = latest.get("expires_at")
            user["last_token_refresh"] = latest.get("last_token_refresh", 0)
            return {"status": "success", "data": latest}

        refresh_tok = (latest.get("refresh_token") if latest else None) or user.get("refresh_token")
        if not refresh_tok:
            return {"status": "failed", "message": "No refresh token available"}
        url = f"{BASE_URL}/api/v1/auth/token/refresh"
        hdr_src = latest or user
        headers = get_ryze_headers(hdr_src)
        payload = {
            "msisdn": normalize_msisdn(target_msisdn or hdr_src.get("msisdn")),
            "refresh_token": refresh_tok,
            "refreshToken": refresh_tok,
            "isLogoutFromAll": False
        }
        try:
            r = _request_with_429_retry("POST", url, headers=headers, json_data=payload, timeout=12)
            res = r.json()
            if not isinstance(res, dict):
                return {"status": "error", "message": f"HTTP {getattr(r, 'status_code', None)}"}
            d = _as_dict(res.get("data"))
            new_acc = d.get("access_token")
            if res.get("status") == "success" and new_acc:
                new_ref = d.get("refresh_token") or refresh_tok
                new_exp = d.get("expires_at")
                now_ts = int(time.time())
                if target_msisdn:
                    save_sim_account(
                        uid,
                        target_msisdn,
                        access_token=new_acc,
                        refresh_token=new_ref,
                        expires_at=new_exp,
                        last_token_refresh=now_ts,
                    )
                else:
                    save_user(
                        uid,
                        access_token=new_acc,
                        refresh_token=new_ref,
                        expires_at=new_exp,
                        last_token_refresh=now_ts,
                    )
                user["access_token"] = new_acc
                user["refresh_token"] = new_ref
                user["expires_at"] = new_exp
                user["last_token_refresh"] = now_ts
            return res
        except Exception as e:
            return {"status": "error", "message": str(e)}

def ryze_api_request(user, method, path, params=None, json_data=None, timeout=12, auto_refresh=True):
    """Unified authenticated Ryze API request with 429 retry and transparent once-per-call token refresh."""
    url = f"{BASE_URL}{path}" if path.startswith("/") else path
    def _send():
        headers = get_ryze_headers(user)
        return _request_with_429_retry(method, url, headers=headers, params=params, json_data=json_data, timeout=timeout)

    def _parse(resp):
        status_code = getattr(resp, "status_code", 200)
        try:
            data = resp.json()
            if not isinstance(data, dict):
                data = {"status": "error", "message": f"HTTP {status_code}"}
        except Exception:
            data = {"status": "error", "message": f"HTTP {status_code}"}
        if status_code == 401 and not is_auth_error(data):
            data.setdefault("status", "error")
            data.setdefault("error", {"code": "AUTH_1002"})
        elif status_code >= 400 and data.get("status") not in ("failed", "error"):
            data["status"] = "error"
            data.setdefault("message", f"HTTP {status_code}")
        return data

    try:
        r = _send()
        res = _parse(r)
        if (
            (getattr(r, "status_code", 200) == 401 or is_auth_error(res))
            and auto_refresh
            and user
            and user.get("refresh_token")
        ):
            ref = api_refresh_token(user)
            if ref.get("status") == "success":
                r = _send()
                res = _parse(r)
        return res
    except Exception as e:
        return {"status": "error", "message": str(e)}

def api_get_me(user):
    return ryze_api_request(user, "GET", "/api/v1/me")

def api_get_products():
    url = f"{BASE_URL}/api/v1/products"
    headers = get_ryze_headers()
    try:
        r = api_get(url, headers=headers, timeout=12)
        res = r.json()
        return res if isinstance(res, dict) else {"status": "error", "message": f"HTTP {getattr(r, 'status_code', None)}"}
    except Exception as e:
        return {"status": "error", "message": str(e)}

_PRODUCTS_CACHE_LOCK = threading.Lock()
_PRODUCTS_CACHE = {"ts": 0.0, "data": None}
PRODUCTS_CACHE_TTL = 600

def get_products_catalog(force_refresh=False):
    """Fetches and caches public /api/v1/products data for Store and Offers browser."""
    now = time.time()
    with _PRODUCTS_CACHE_LOCK:
        cached = _PRODUCTS_CACHE.get("data")
        if not force_refresh and cached and (now - _PRODUCTS_CACHE.get("ts", 0.0)) < PRODUCTS_CACHE_TTL:
            return cached
    res = api_get_products()
    if isinstance(res, dict) and res.get("status") == "success" and isinstance(res.get("data"), dict):
        with _PRODUCTS_CACHE_LOCK:
            _PRODUCTS_CACHE["data"] = res["data"]
            _PRODUCTS_CACHE["ts"] = now
        return res["data"]
    with _PRODUCTS_CACHE_LOCK:
        return _PRODUCTS_CACHE.get("data") or {}

def _format_validity_bilingual(validity, unit):
    if validity is None or str(validity).strip() == "":
        return "N/A", "N/A"
    u_low = str(unit or "Days").strip().lower()
    if "hour" in u_low:
        return f"{validity} Hr" if str(validity) == "1" else f"{validity} Hrs", f"{to_bn_digits(validity)} ঘণ্টা"
    if "month" in u_low:
        return f"{validity} Month" if str(validity) == "1" else f"{validity} Months", f"{to_bn_digits(validity)} মাস"
    en_unit = "Day" if str(validity) == "1" else "Days"
    return f"{validity} {en_unit}", f"{to_bn_digits(validity)} দিন"

def get_coin_packs():
    """Returns live synced loyalty coin packs from /api/v1/products, falling back to COIN_PACKS."""
    catalog = get_products_catalog()
    loyalty_list = catalog.get("loyalty") if isinstance(catalog, dict) else None
    if isinstance(loyalty_list, list) and loyalty_list:
        parsed = []
        for item in loyalty_list:
            if not isinstance(item, dict):
                continue
            pid = item.get("id")
            pcode = item.get("product_code")
            price = item.get("price")
            name = item.get("name")
            if pid is None or not pcode or price is None or not name:
                continue
            val_en, val_bn = _format_validity_bilingual(item.get("validity"), item.get("validity_unit"))
            parsed.append((str(pid), str(pcode), float(price), str(name).strip(), val_en, val_bn))
        if parsed:
            parsed.sort(key=lambda p: p[2])
            return parsed
    return list(COIN_PACKS)

def get_coin_pack_map():
    return {p[0]: p for p in get_coin_packs()}

# ================= COINS & GAMIFICATION APIS =================
def api_get_loyalty_profile(user):
    return ryze_api_request(user, "GET", "/api/v1/loyalty/profile")

def api_get_partner_token(user, partner="onmobile-gamification"):
    return ryze_api_request(user, "GET", f"/api/v1/tps/partner-tokens/{partner}")

def api_get_daily_checkin_gamification(user):
    return ryze_api_request(user, "GET", "/api/v1/campaigns/daily-checkin-gamification")

def api_get_targeted_campaigns(user, modality="refer-and-earn"):
    return ryze_api_request(user, "GET", f"/api/v1/campaigns/targeted-campaigns/modality/{modality}")

def api_claim_targeted_campaign_reward(user, campaign_code, reward_code, product_code=None, product_id=None, slab_id=None, modality=None):
    path = "/api/v1/campaigns/targeted-campaigns/reward/claim"
    if modality:
        path += f"?modality={modality}"
    payload = {
        "campaign_code": campaign_code,
        "reward_code": reward_code,
        "msisdn": normalize_msisdn(user["msisdn"]),
        "product_code": product_code,
        "product_id": product_id,
        "slab_id": slab_id
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    return ryze_api_request(user, "POST", path, json_data=payload)

def call_gamize_api(endpoint, method="GET", partner_token="", params=None, json_data=None):
    """
    Communicates with OnMobile Gamize backend (https://api.gamize.com)
    using credentials loaded from environment configuration.
    """
    if not GAMIZE_API_KEY:
        return {"error": "GAMIZE_API_KEY is not configured"}
    base_gamize = "https://api.gamize.com"
    url = f"{base_gamize}{endpoint}"
    headers = {
        "User-Agent": "okhttp/4.12.0",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Gamification-API-Key": GAMIZE_API_KEY,
        "X-Gamification-Identifier-Key": str(partner_token),
        "referer": ""
    }
    try:
        r = _request_with_429_retry(method, url, headers=headers, params=params, json_data=json_data, timeout=12)
        status_code = getattr(r, "status_code", 200)
        try:
            data = r.json()
        except Exception:
            return {"error": f"HTTP {status_code}", "status_code": status_code, "text": getattr(r, "text", "")[:200]}
        if status_code >= 400:
            if isinstance(data, dict):
                data["_http_status"] = status_code
                data.setdefault("error", data.get("message") or f"HTTP {status_code}")
                return data
            return {"error": f"HTTP {status_code}", "status_code": status_code}
        return data
    except Exception as e:
        logger.warning("Gamize API exception (%s): %s", endpoint, e)
        return {"error": str(e)}

def _process_full_coin_claim_detailed(user):
    logs = []
    total_coins_gained = 0
    had_error = False
    error_reasons = []
    campaign_claimed = False
    fallback_coins = _as_int((user or {}).get("current_coins"), 0)

    # 1. Check Daily Check-In status in Ryze
    checkin_res = _as_dict(api_get_daily_checkin_gamification(user))
    c_data = _as_dict(checkin_res.get("data"))
    if checkin_res.get("status") == "success" and c_data:
        daily_data = _as_dict(c_data.get("daily_checkin_gamification_data")) or c_data
        cur_count = _as_int(daily_data.get("current_checkin_count"), 0)
        tgt_count = _as_int(daily_data.get("target_checkin_count"), 7)
        logs.append(f"📅 <b>Daily Check-in Progress:</b> {cur_count}/{tgt_count} days")
    elif checkin_res.get("status") in ("error", "failed"):
        had_error = True
        error_reasons.append(f"daily_checkin: {checkin_res.get('message') or checkin_res.get('error') or 'failed'}")

    # 2. Get Gamification partner token for OnMobile
    token_res = _as_dict(api_get_partner_token(user, "onmobile-gamification"))
    partner_token = _as_dict(token_res.get("data")).get("token") if token_res.get("status") == "success" else None
    if not partner_token:
        had_error = True
        err_msg = token_res.get("message") or token_res.get("error") or "missing partner token"
        error_reasons.append(f"partner_token: {err_msg}")

    # 3. Discover Active Coin Spin Rules (skip HTML5 mini_games / Pool that award 0 coins)
    spin_rule_names = ["Slot150K", "Jackpot15K"]
    streak_rule_names = ["daily_streak"]

    if checkin_res.get("status") == "success" and c_data:
        for k in ["daily_games_data", "milestone_game_data"]:
            gd = _as_dict(c_data.get(k))
            if gd and gd.get("rule_name"):
                r_name = gd["rule_name"]
                if r_name not in spin_rule_names and r_name != "Pool" and gd.get("game_type") != "mini_game":
                    spin_rule_names.append(r_name)

    # 4. If partner token available, call Gamize APIs
    if partner_token:
        # A. Claim Daily Streak Rewards on Gamize (if active)
        for s_rule in streak_rule_names:
            streak_res = call_gamize_api(
                "/GamificationUserService/reward/get/daily/streak/reward",
                method="GET",
                partner_token=partner_token,
                params={"ruleName": s_rule, "rewardWon": "true", "lang": "en"}
            )
            if isinstance(streak_res, dict) and "error" not in streak_res:
                st_val = str(streak_res.get("status") or "").strip().lower()
                msg = streak_res.get("message") or streak_res.get("status")
                if st_val not in ("failed", "failure", "error") and (
                    streak_res.get("rewardWon") or streak_res.get("isRewarded") or "success" in str(msg).lower()
                ):
                    coins = _as_int(streak_res.get("coins"), 0)
                    total_coins_gained += coins
                    logs.append(f"🔥 <b>Daily Streak ({esc(s_rule)}):</b> Claimed successfully! (+{coins:,} Coins)")
                elif msg and str(msg).lower() != "none":
                    logs.append(f"ℹ️ <b>Streak ({esc(s_rule)}):</b> {esc(msg)}")

        # B. Claim Spin Wheel & Game Rewards on Gamize (APK-verified 4-step sequence)
        for sp_rule in spin_rule_names:
            rule_reward = call_gamize_api(
                "/GamificationUserService/reward/get/rule/reward",
                method="GET",
                partner_token=partner_token,
                params={"ruleName": sp_rule, "lang": "en"}
            )

            if not isinstance(rule_reward, dict) or "error" in rule_reward or "widget" not in rule_reward:
                had_error = True
                err_desc = rule_reward.get("error") if isinstance(rule_reward, dict) else "invalid response"
                error_reasons.append(f"{sp_rule}: {err_desc}")
                logger.warning("Gamize rule %s check failed (uid=%s): %s", sp_rule, user.get("user_id"), err_desc)
                continue

            w = _as_dict(rule_reward.get("widget"))
            if not w or not w.get("display") or _as_int(w.get("noOfSpinsLeft"), 0) <= 0:
                continue

            sp = _as_dict(w.get("spinWheel") or w.get("games"))
            if not w.get("spinWheel") and _as_int(sp.get("coins"), 0) <= 0 and _as_int(sp.get("pointsWon"), 0) <= 0:
                continue

            sess_id = w.get("sessionId", "")

            template_id = str(sp.get("id") or "")
            rule_id = str(sp.get("ruleId") or sp_rule)
            offer_id = str(sp.get("offerId") or "")
            org_id = str(sp.get("orgId") or "214")
            type_code = sp.get("type", 2)
            reward_coins = _as_int(sp.get("coins"), 0)
            reward_points = _as_int(sp.get("pointsWon") or sp.get("points"), 0)
            quad_res = sp.get("result", 0)
            reward_type = sp.get("rewardType", 3)
            message_text = sp.get("winingText") or "win"
            win_status = sp.get("winStatus", True)
            voucher_code = sp.get("voucher", "")

            # Step 2: Activity Displayed
            disp_payload = {
                "templateId": template_id,
                "ruleId": rule_id,
                "offerId": offer_id,
                "type": type_code,
                "sessionId": sess_id
            }
            disp_res = call_gamize_api(
                "/GamificationUserService/usertransaction/activity/displayed",
                method="POST",
                partner_token=partner_token,
                json_data=disp_payload
            )

            activity_id = ""
            if isinstance(disp_res, dict) and "error" not in disp_res:
                activity_id = str(_as_dict(disp_res.get("UserTransaction")).get("id") or disp_res.get("id") or "")

            if not activity_id:
                had_error = True
                err_desc = disp_res.get("error") if isinstance(disp_res, dict) else "missing activity_id"
                error_reasons.append(f"{sp_rule} displayed: {err_desc}")
                logger.warning("Gamize displayed failed for %s (uid=%s): %s", sp_rule, user.get("user_id"), err_desc)
                continue

            # Step 3: Activity Played
            play_payload = {
                "id": activity_id,
                "templateId": template_id,
                "ruleId": rule_id,
                "offerId": offer_id,
                "type": type_code
            }
            play_res = call_gamize_api(
                "/GamificationUserService/usertransaction/activity/played",
                method="POST",
                partner_token=partner_token,
                json_data=play_payload
            )
            if not isinstance(play_res, dict) or "error" in play_res:
                had_error = True
                err_desc = play_res.get("error") if isinstance(play_res, dict) else str(play_res)
                error_reasons.append(f"{sp_rule} played: {err_desc}")
                logger.warning("Gamize played failed for %s (uid=%s): %s", sp_rule, user.get("user_id"), err_desc)
                continue

            # Step 4: Activity Reward Won
            won_payload = {
                "id": activity_id,
                "offerId": offer_id,
                "orgId": org_id,
                "ruleId": rule_id,
                "templateId": template_id,
                "type": type_code,
                "text": message_text,
                "winStatus": win_status,
                "rewardType": reward_type,
                "voucherCode": voucher_code,
                "coins": reward_coins,
                "points": reward_points,
                "result": quad_res
            }
            won_res = call_gamize_api(
                "/GamificationUserService/usertransaction/activity/rewardwon",
                method="POST",
                partner_token=partner_token,
                json_data=won_payload
            )

            won_status = str(won_res.get("status") or "").strip().lower() if isinstance(won_res, dict) else ""
            if isinstance(won_res, dict) and "error" not in won_res and won_status not in ("failed", "failure", "error"):
                msg = won_res.get("message") or won_res.get("status") or ("Success" if won_res.get("winStatus") else "")
                if msg:
                    logs.append(f"🎡 <b>Spin / Reward ({esc(sp_rule)}):</b> {esc(msg)} (+{reward_coins:,} Coins)")
                if "success" in str(msg).lower() or won_res.get("winStatus"):
                    total_coins_gained += reward_coins
            else:
                had_error = True
                err_desc = (won_res.get("error") or won_res.get("message") or won_status) if isinstance(won_res, dict) else str(won_res)
                error_reasons.append(f"{sp_rule} rewardwon: {err_desc}")
                logger.warning("Gamize rewardwon failed for %s (uid=%s): %s", sp_rule, user.get("user_id"), err_desc)
                if isinstance(disp_res, dict) and disp_res.get("message"):
                    logs.append(f"🎡 <b>Spin ({esc(sp_rule)}):</b> {esc(disp_res.get('message'))}")
    else:
        logs.append("⚠️ Gamification partner session token not found.")

    # 5. Check Targeted Campaigns (refer-and-earn / milestone)
    for mod in ["refer-and-earn", "rne-milestone"]:
        tc_res = _as_dict(api_get_targeted_campaigns(user, modality=mod))
        tc_data = _as_dict(tc_res.get("data"))
        if tc_res.get("status") == "success" and tc_data:
            c_list = tc_data.get("campaigns") or tc_data.get("milestones") or []
            if isinstance(c_list, list):
                for c in c_list:
                    if not isinstance(c, dict):
                        continue
                    progress = _as_float(c.get("progress"), 0.0)
                    if progress >= 100:
                        c_code = c.get("campaign_code")
                        r_code = c.get("reward_code", "coin")
                        p_code = c.get("product_code")
                        p_id = c.get("product_id")
                        s_id = c.get("slab_id")
                        cl_res = _as_dict(api_claim_targeted_campaign_reward(user, c_code, r_code, p_code, p_id, s_id, modality=mod))
                        if cl_res.get("status") == "success":
                            campaign_claimed = True
                            c_coins = _as_int(_as_dict(cl_res.get("data")).get("coins") or c.get("reward_amount") or c.get("coins"), 0)
                            if c_coins > 0:
                                total_coins_gained += c_coins
                            logs.append(f"🎁 <b>Campaign ({esc(c_code)}):</b> Reward claimed successfully!")

    # 6. Fetch Final Loyalty Coins (preserve previous balance if lookup fails transiently)
    l_res = _as_dict(api_get_loyalty_profile(user))
    l_data = _as_dict(l_res.get("data"))
    if l_res.get("status") == "success" and l_data:
        coins_now = _as_int(l_data.get("available_point"), fallback_coins)
        if campaign_claimed and total_coins_gained == 0 and coins_now > fallback_coins > 0:
            total_coins_gained = coins_now - fallback_coins
    else:
        coins_now = fallback_coins + total_coins_gained

    meta = {"had_error": had_error, "error_reasons": error_reasons}
    _THREAD_LOCAL.last_claim_meta = meta
    return logs, total_coins_gained, coins_now, meta

def process_full_coin_claim(user):
    logs, total_coins_gained, coins_now, _meta = _process_full_coin_claim_detailed(user)
    return logs, total_coins_gained, coins_now


def _expire_sim_credentials(user_id, msisdn=None):
    """Expires credentials ONLY for the specified SIM; never wipes a different active SIM in users."""
    with get_user_lock(user_id):
        u = get_user(user_id)
        active_msisdn = u.get("msisdn") if u else None
        if msisdn:
            with closing(get_db_connection()) as conn:
                with conn:
                    conn.execute(
                        "UPDATE sim_accounts SET access_token = NULL, refresh_token = NULL, expires_at = NULL "
                        "WHERE user_id = ? AND msisdn = ?",
                        (user_id, msisdn)
                    )
            _sync_backup_sims(user_id, get_user_sims(user_id, active_only=False))
        if msisdn is None or (active_msisdn and msisdn == active_msisdn):
            save_user(
                user_id,
                _sync_sim=False,
                access_token=None,
                refresh_token=None,
                expires_at=None,
                otp_token=None,
            )

def _check_and_format_milestone_unlock(user, coins_now, lang="en"):
    """Checks if coins_now crossed a new Coin Store tier and returns (new_tier, banner_html)."""
    prev_tier = int((user or {}).get("last_alert_tier") or 0)
    packs = get_coin_packs()
    affordable = [p for p in packs if int(p[2]) <= int(coins_now or 0)]
    if not affordable:
        return prev_tier, ""
    top_pack = max(affordable, key=lambda p: int(p[2]))
    top_price = int(top_pack[2])
    if top_price <= prev_tier:
        return prev_tier, ""
    val_txt = top_pack[5] if lang == "bn" else top_pack[4]
    banner = (
        f"\n🔓 <b>{L(lang, 'Store Goal Reached', 'স্টোর টার্গেট পূরণ হয়েছে')}:</b> "
        f"{L(lang, f'You can now exchange <b>{esc(top_pack[3])} ({esc(val_txt)})</b>!', f'আপনি এখন <b>{esc(top_pack[3])} ({esc(val_txt)})</b> এক্সচেঞ্জ করতে পারবেন!')}"
    )
    return top_price, banner

def run_auto_claim_for_user(u, trigger_name="Daily Schedule", notify_admin=False, message_id=None, slot_id=None):
    user_id = u["user_id"]
    msisdn = u.get("msisdn")
    lang = get_user_lang(u)
    t1 = ((u.get("claim_times") or "00:02").split(",")[0].strip() or "00:02")
    sched_str = format_schedule_compact(t1, lang)
    try:
        check_l = api_get_loyalty_profile(u)
        if is_auth_error(check_l) and u.get("refresh_token"):
            # Fallback refresh attempt if caller mocked api_get_loyalty_profile without auto-refresh
            ref_res = api_refresh_token(u)
            if ref_res.get("status") == "success" and "access_token" in ref_res.get("data", {}):
                u["access_token"] = ref_res["data"]["access_token"]
                u["refresh_token"] = ref_res["data"].get("refresh_token", u.get("refresh_token"))
                check_l = api_get_loyalty_profile(u)

        if is_auth_error(check_l):
            _expire_sim_credentials(user_id, msisdn)
            msisdn_esc = esc(msisdn or "N/A")
            reply = build_header("⚠️ <b>RYZE SESSION EXPIRED</b>", "⚠️ <b>আপনার RYZE সেশন এক্সপায়ার হয়েছে!</b>", lang) + (
                f"<blockquote>"
                f"📱 <b>{L(lang, 'SIM', 'সিম নম্বর')}:</b> <code>{msisdn_esc}</code>\n"
                f"⏰ <b>{L(lang, 'Auto-Claim Time', 'অটো-ক্লেইম সময়')}:</b> <code>{esc(sched_str)}</code>\n"
                f"⚠️ <b>{L(lang, 'Status', 'স্ট্যাটাস')}:</b> {L(lang, 'Session expired / logged out', 'সেশন এক্সপায়ার / লগআউট হয়ে গেছে')}\n\n"
                f"{L(lang, 'Tap <b>Login Again</b> below so you do not miss up to <b>165K+ Coins</b> from daily rewards, spins & 7-day milestones.', 'দৈনিক রিওয়ার্ড, স্পিন ও ৭-দিনের মাইলস্টোনসহ সর্বোচ্চ <b>১৬৫K+ কয়েন</b> মিস না করতে নিচের <b>আবার লগইন করুন</b> বাটনে ট্যাপ করুন।')}"
                f"</blockquote>"
            )
            markup = InlineKeyboardMarkup()
            markup.row(pbtn(L(lang, "🔑 Login Again", "🔑 আবার লগইন করুন"), callback_data="start_login", style="success"))
            markup.row(pbtn(L(lang, "🔕 Mute Login Reminders", "🔕 লগইন রিমাইন্ডার বন্ধ করুন"), callback_data="stop_notifications", style="danger"))
            add_footer_buttons(markup, lang=lang)
            render_view(user_id, reply, reply_markup=markup, message_id=message_id)
            return False, ["Session expired"], 0, 0

        _THREAD_LOCAL.last_claim_meta = None
        logs, total_coins, coins_now = process_full_coin_claim(u)
        claim_meta = getattr(_THREAD_LOCAL, "last_claim_meta", None) or {}
        if claim_meta.get("had_error") and total_coins == 0:
            err_reasons = claim_meta.get("error_reasons") or ["Transient API/rate-limit failure"]
            logger.warning("Auto-claim failed transiently for user %s (%s): %s", user_id, msisdn, "; ".join(err_reasons))
            return False, err_reasons, 0, coins_now

        streak_days, total_claimed = update_sim_streak(user_id, msisdn, total_coins)
        new_tier, milestone_banner = _check_and_format_milestone_unlock(u, coins_now, lang=lang)

        now_bst_str = datetime.now(BST).strftime("%I:%M %p, %d %b %Y")
        persist_fields = {
            "current_coins": coins_now,
            "last_auto_claim": f"{now_bst_str} BST",
            "last_alert_tier": new_tier,
        }
        if slot_id:
            persist_fields["last_auto_slot"] = slot_id
        save_sim_account(user_id, msisdn, **persist_fields)

        claim_trigger = "Manual" if ("manual" in str(trigger_name).lower() or "ম্যানুয়াল" in str(trigger_name)) else f"Auto-Claim ({trigger_name})"
        reply = build_claim_summary_message(u, claim_trigger, total_coins, coins_now, streak_days)
        if milestone_banner:
            reply = f"{reply}\n{milestone_banner.lstrip()}"

        markup = InlineKeyboardMarkup()
        markup.row(
            pbtn(L(lang, "📊 Balance", "📊 ব্যালেন্স"), callback_data="my_balance", style="primary"),
            pbtn(L(lang, "🛒 Store", "🛒 স্টোর"), callback_data="coins_buy_menu", style="primary")
        )
        add_footer_buttons(markup, lang=lang)

        try:
            render_view(user_id, reply, reply_markup=markup, message_id=message_id)
        except Exception as tg_err:
            logger.warning("Failed sending auto-claim report to user %s (%s): %s", user_id, msisdn, tg_err)

        # NOTIFY ADMIN OF THE CLAIM RUN (for manual claims or single tests)
        if notify_admin:
            notify_admin_claim(u, claim_trigger, total_coins, coins_now, streak_days)

        return True, logs, total_coins, coins_now
    except Exception as e:
        logger.exception("Auto claim error for user %s (%s): %s", user_id, msisdn, e)
        return False, [str(e)], 0, 0

def evaluate_due_sim_slot(u, now_bst=None):
    """Checks if a SIM account is currently due for auto-claim (supports cross-midnight windows & strict per-slot dedup)."""
    if not u or u.get("bot_blocked") or u.get("auto_claim", 1) == 0:
        return None
    if not is_subscription_active(u):
        return None
    if now_bst is None:
        now_bst = datetime.now(BST)
    cur_mins = now_bst.hour * 60 + now_bst.minute
    user_times_str = u.get("claim_times") or "00:02"
    slots = [s.strip() for s in user_times_str.split(",") if s.strip()]
    for slot in slots:
        try:
            p_parts = slot.split(":")
            s_h = int(p_parts[0])
            s_m = int(p_parts[1]) if len(p_parts) > 1 else 0
            if not (0 <= s_h <= 23 and 0 <= s_m <= 59):
                continue
        except Exception:
            continue
        sched_mins = s_h * 60 + s_m
        diff_mins = (cur_mins - sched_mins) % 1440
        if 0 <= diff_mins <= 20:
            sched_dt = (now_bst - timedelta(days=1)) if cur_mins < sched_mins else now_bst
            sched_date = sched_dt.strftime("%Y-%m-%d")
            slot_id = f"{sched_date}_{s_h:02d}:{s_m:02d}"
            if str(u.get("last_auto_slot") or "") == slot_id:
                continue
            period_label = "Night" if (s_h < 6 or s_h >= 20) else ("Noon" if (11 <= s_h < 15) else ("Morning" if s_h < 11 else "Afternoon"))
            t_title = f"{period_label} {s_h % 12 or 12}:{s_m:02d}"
            return t_title, slot_id
    return None

_AUTO_RETRY_COUNTS = {}

def _mask_msisdn_short(msisdn):
    s = str(msisdn or "")
    if len(s) >= 7:
        return f"{s[:3]}***{s[-3:]}"
    return s or "N/A"

def _execute_claim_batch(items, runner_fn, max_workers=3, min_interval_sec=1.6, retry_cooldown_sec=25.0):
    """Runs paced batch claims and performs one cooldown retry pass on transient failures."""
    def _item_sim(it):
        return it[0] if isinstance(it, tuple) else it

    def _run_pass(pass_items, workers, interval):
        pacer = _RatePacer(interval)
        outcomes = {}

        def _exec(idx, it):
            pacer.wait_turn()
            return idx, runner_fn(it)

        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futures = [pool.submit(_exec, idx, it) for idx, it in enumerate(pass_items)]
            for fut in as_completed(futures):
                try:
                    idx, res = fut.result()
                    outcomes[idx] = res
                except Exception as exc:
                    logger.error("Concurrent batch task exception: %s", exc)
        return outcomes

    if not items:
        return {
            "processed": 0, "earned": 0, "zero_ok": 0, "failed": 0,
            "total_coins": 0, "failed_details": [], "zero_details": [],
            "failed_items": [], "succeeded_items": [],
        }

    pass1 = _run_pass(items, max_workers, min_interval_sec)
    final_results = {}
    retry_indices = []
    for idx, _it in enumerate(items):
        res = pass1.get(idx, (False, ["Worker exception"], 0, 0))
        ok, logs, _gained, _coins = res
        reason = "; ".join(str(x) for x in (logs or []))
        if not ok and "session expired" not in reason.lower():
            retry_indices.append(idx)
        else:
            final_results[idx] = res

    if retry_indices:
        if retry_cooldown_sec > 0:
            logger.info("Batch pass 2: sleeping %.1fs before retrying %d transient failure(s)...", retry_cooldown_sec, len(retry_indices))
            time.sleep(retry_cooldown_sec)
        retry_items = [items[i] for i in retry_indices]
        pass2 = _run_pass(retry_items, min(2, max_workers), max(min_interval_sec, 2.0))
        for pos, orig_idx in enumerate(retry_indices):
            final_results[orig_idx] = pass2.get(pos, (False, ["Retry worker exception"], 0, 0))

    earned = 0
    zero_ok = 0
    failed = 0
    total_coins = 0
    failed_details = []
    zero_details = []
    failed_items = []
    succeeded_items = []

    for idx, it in enumerate(items):
        ok, logs, gained, _coins = final_results.get(idx, (False, ["Unknown error"], 0, 0))
        sim_obj = _item_sim(it)
        uid = sim_obj.get("user_id")
        ms_masked = _mask_msisdn_short(sim_obj.get("msisdn"))
        if ok:
            succeeded_items.append(it)
            if (gained or 0) > 0:
                earned += 1
                total_coins += gained
            else:
                zero_ok += 1
                zero_details.append(f"{uid} ({ms_masked})")
        else:
            failed += 1
            failed_items.append((it, logs))
            reason_txt = "; ".join(str(x) for x in (logs or ["Failed"]))[:80]
            failed_details.append(f"{uid} ({ms_masked}): {reason_txt}")

    return {
        "processed": len(items),
        "earned": earned,
        "zero_ok": zero_ok,
        "failed": failed,
        "total_coins": total_coins,
        "failed_details": failed_details,
        "zero_details": zero_details,
        "failed_items": failed_items,
        "succeeded_items": succeeded_items,
    }

def _build_referral_links(user_id):
    bot_uname = _get_bot_username()
    ref_link = f"https://t.me/{bot_uname}?start=ref_{int(user_id)}"
    share_url = (
        f"https://t.me/share/url?url={quote(ref_link, safe='')}"
        f"&text={quote('Ryze Daily Free 165K Coins Auto-Claim Bot!')}"
    )
    return ref_link, share_url

def expire_overdue_subscriptions(now_ts=None):
    """Automatically logs out non-admin users whose 30-day subscription has expired."""
    now_val = int(now_ts if now_ts is not None else time.time())
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute(f"""
            SELECT {_USER_COLUMNS}
            FROM users
            WHERE user_id != ?
              AND access_token IS NOT NULL AND access_token != ''
              AND COALESCE(admin_approved, 0) = 0
              AND COALESCE(sub_expires_at, 0) <= ?
        """, (ADMIN_ID, now_val))
        expired_rows = c.fetchall()

    expired_users = [_row_to_user_dict(r) for r in expired_rows]
    count = 0
    for u in expired_users:
        uid = u["user_id"]
        lang = get_user_lang(u)
        old_msisdn = u.get("msisdn") or "N/A"
        handle_user_logout(uid)
        count += 1
        if u.get("bot_blocked"):
            continue
        fresh_u = get_user(uid) or u
        total, cycle, rem, _exp = get_referral_progress(fresh_u)
        ref_link, share_url = _build_referral_links(uid)
        days_bn = to_bn_digits(SUBSCRIPTION_DAYS)
        msg_txt = build_header(
            f"⏰ <b>{SUBSCRIPTION_DAYS}-DAY SUBSCRIPTION EXPIRED</b>",
            f"⏰ <b>{days_bn} দিনের সাবস্ক্রিপশন শেষ হয়েছে</b>",
            lang,
        ) + (
            f"<blockquote>"
            f"📱 <b>{L(lang, 'Logged Out Number', 'লগআউট হওয়া নম্বর')}:</b> <code>{esc(old_msisdn)}</code>\n"
            f"🔒 <b>{L(lang, 'Status', 'স্ট্যাটাস')}:</b> {L(lang, f'Auto-logged out after {SUBSCRIPTION_DAYS} days', f'{days_bn} দিন পূর্ণ হওয়ায় স্বয়ংক্রিয়ভাবে লগআউট করা হয়েছে')}\n"
            f"👥 <b>{L(lang, 'Renewal Progress', 'রিনিউ প্রোগ্রেস')}:</b> <code>{cycle}/{REQUIRED_REFERRALS}</code> "
            f"<i>({L(lang, f'{rem} more referrals needed', f'আরও {to_bn_digits(rem)}টি রেফার প্রয়োজন')})</i>\n\n"
            f"📌 <b>{L(lang, 'Your Referral Link', 'আপনার রেফারেল লিংক')}:</b>\n<code>{esc(ref_link)}</code>"
            f"</blockquote>\n\n"
            f"💡 <i>{L(lang, f'Invite {REQUIRED_REFERRALS} friends (who join the channels) to unlock another {SUBSCRIPTION_DAYS} days of Login & Auto-Claim!', f'আবার {days_bn} দিনের লগইন ও অটো-ক্লেইম চালু করতে {to_bn_digits(REQUIRED_REFERRALS)} জন বন্ধুকে আপনার লিংক থেকে চ্যানেলে জয়েন করান!')}</i>"
        )
        mk = InlineKeyboardMarkup()
        mk.row(pbtn(L(lang, "🚀 Share Invite Link", "🚀 ইনভাইট লিংক শেয়ার করুন"), url=share_url, style="success"))
        mk.row(pbtn(L(lang, "🔄 Check Progress", "🔄 প্রোগ্রেস দেখুন"), callback_data="refer_menu", style="primary"))
        safe_telegram_call(bot.send_message, uid, msg_txt, reply_markup=mk, user_id=uid, raise_on_other=False)
    if count:
        logger.info("Auto-logged out %d user(s) due to %d-day subscription expiry.", count, SUBSCRIPTION_DAYS)
    return count

def upgrade_existing_referral_subscriptions(old_days=30, target_days=SUBSCRIPTION_DAYS, notify_users=False):
    """Extends active referral-unlocked users from old_days (30) to target_days (90) idempotently."""
    delta_days = int(target_days) - int(old_days)
    if delta_days <= 0:
        return 0
    now_val = int(time.time())
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute(f"""
            SELECT {_USER_COLUMNS}
            FROM users
            WHERE user_id != ?
              AND COALESCE(admin_approved, 0) = 0
              AND COALESCE(referrals_consumed, 0) >= ?
              AND COALESCE(sub_expires_at, 0) > ?
        """, (ADMIN_ID, REQUIRED_REFERRALS, now_val))
        rows = c.fetchall()

    upgraded = 0
    for row in rows:
        u = _row_to_user_dict(row)
        uid = u["user_id"]
        cycles = _as_int(u.get("referrals_consumed"), 0) // REQUIRED_REFERRALS
        if cycles <= 0:
            continue
        cur_exp = _as_int(u.get("sub_expires_at"), 0)
        # Skip if already upgraded beyond the legacy old_days ceiling
        max_legacy_exp = now_val + cycles * (int(old_days) + 5) * 86400
        if cur_exp > max_legacy_exp:
            continue
        new_exp = cur_exp + cycles * delta_days * 86400
        save_user(uid, _sync_sim=False, sub_expires_at=new_exp)
        upgraded += 1
        if notify_users and not u.get("bot_blocked"):
            lang = get_user_lang(u)
            exp_str = _format_sub_expiry_str(new_exp, lang)
            days_bn = to_bn_digits(target_days)
            msg_txt = (
                f"🎉 <b>{L(lang, f'Subscription Upgraded to {target_days} Days!', f'আপনার সাবস্ক্রিপশন {days_bn} দিনে উন্নীত হয়েছে!')}</b>\n\n"
                f"<blockquote>"
                f"📅 <b>{L(lang, 'New Valid Until', 'নতুন মেয়াদ')}:</b> <code>{esc(exp_str)}</code>"
                f"</blockquote>"
            )
            safe_telegram_call(bot.send_message, uid, msg_txt, user_id=uid, raise_on_other=False)
    flush_backup_to_disk_now()
    return upgraded

def auto_claim_worker():
    """Runs continuously in background, enforcing 90-day expiry and triggering daily auto-claim."""
    time.sleep(20)
    last_ref_sweep = 0.0
    while True:
        try:
            now_mono = time.monotonic()
            if (now_mono - last_ref_sweep) >= 120.0:
                verify_pending_referrals()
                last_ref_sweep = now_mono
            expire_overdue_subscriptions()
            now_bst = datetime.now(BST)
            current_date_str = now_bst.strftime("%Y-%m-%d")
            current_hour = now_bst.hour
            current_minute = now_bst.minute

            # 1. Collect due SIM accounts (deduped via last_auto_slot, cross-midnight safe)
            sims = [s for s in get_all_active_sim_accounts() if is_subscription_active(s)]
            due_tasks = []
            batch_title = ""
            for sim in sims:
                due = evaluate_due_sim_slot(sim, now_bst=now_bst)
                if not due:
                    continue
                t_title, slot_id = due
                retry_key = (sim["user_id"], sim.get("msisdn"), slot_id)
                if _AUTO_RETRY_COUNTS.get(retry_key, 0) >= 2:
                    continue
                if not batch_title:
                    batch_title = t_title
                due_tasks.append((sim, t_title, slot_id))

            if due_tasks:
                def _run_one(item):
                    s_obj, trig, sl_id = item
                    return run_auto_claim_for_user(s_obj, trigger_name=trig, notify_admin=True, slot_id=sl_id)

                batch_res = _execute_claim_batch(
                    due_tasks,
                    _run_one,
                    max_workers=3,
                    min_interval_sec=1.6,
                    retry_cooldown_sec=25.0,
                )

                for it in batch_res["succeeded_items"]:
                    s_obj, _trig, sl_id = it
                    _AUTO_RETRY_COUNTS.pop((s_obj["user_id"], s_obj.get("msisdn"), sl_id), None)

                for it, f_logs in batch_res["failed_items"]:
                    s_obj, _trig, sl_id = it
                    r_key = (s_obj["user_id"], s_obj.get("msisdn"), sl_id)
                    attempts = _AUTO_RETRY_COUNTS.get(r_key, 0) + 1
                    _AUTO_RETRY_COUNTS[r_key] = attempts
                    reason_str = "; ".join(str(x) for x in (f_logs or []))
                    if "session expired" in reason_str.lower() or attempts >= 2:
                        # Exhausted retries or session expired: lock slot for today so loop stops retrying
                        save_sim_account(s_obj["user_id"], s_obj.get("msisdn"), last_auto_slot=sl_id)

                success_total = batch_res["earned"] + batch_res["zero_ok"]
                end_time_str = datetime.now(BST).strftime("%I:%M %p, %d %b %Y BST")
                _update_metrics(
                    last_batch_at=end_time_str,
                    last_batch_trigger=batch_title or f"{current_hour:02d}:{current_minute:02d}",
                    last_batch_claimed=success_total,
                    last_batch_failed=batch_res["failed"],
                )
                send_admin_batch_report(
                    trigger_title=batch_title or f"{current_hour:02d}:{current_minute:02d}",
                    processed_count=batch_res["processed"],
                    success_count=success_total,
                    failed_count=batch_res["failed"],
                    total_coins_batch=batch_res["total_coins"],
                    end_time_str=end_time_str,
                    zero_coin_count=batch_res["zero_ok"],
                    failed_users_summary=batch_res["failed_details"],
                    zero_users_summary=batch_res["zero_details"],
                )
                gc.collect()

            # Prune stale retry keys older than yesterday/today to keep RAM bounded across midnight
            yesterday_date_str = (now_bst - timedelta(days=1)).strftime("%Y-%m-%d")
            stale_rkeys = [
                k for k in list(_AUTO_RETRY_COUNTS.keys())
                if (current_date_str not in str(k[2]) and yesterday_date_str not in str(k[2]))
            ]
            for k in stale_rkeys:
                _AUTO_RETRY_COUNTS.pop(k, None)

            # 2. At Midnight (00:02 BST), send reminder to unauthenticated / logged-out users
            if current_hour == 0 and 2 <= current_minute <= 25:
                unauth_slot = f"{current_date_str}_unauth_remind"
                unauth_users = get_unauthenticated_users()
                for un_u in unauth_users:
                    u_id = un_u["user_id"]
                    u_lang = get_user_lang(un_u)
                    u_last = str(un_u.get("last_auto_claim") or "")
                    if unauth_slot not in u_last:
                        new_claims = [c.strip() for c in u_last.split(",") if c.strip()]
                        new_claims.append(unauth_slot)
                        save_user(u_id, _sync_sim=False, last_auto_claim=",".join(new_claims[-10:]))
                        try:
                            remind_text = build_header(
                                "🌙 <b>RYZE LOGIN REMINDER</b>",
                                "🌙 <b>আপনার RYZE অ্যাকাউন্ট লগইন নেই!</b>",
                                u_lang
                            ) + (
                                "<blockquote>"
                                f"🎁 <b>{L(u_lang, 'Daily Potential', 'সম্ভাব্য ফ্রি রিওয়ার্ড')}:</b> <code>{L(u_lang, 'Up to 165K+ Coins', 'সর্বোচ্চ ১৬৫K+ কয়েন')}</code>\n"
                                f"⏰ <b>{L(u_lang, 'Default Auto-Claim', 'ডিফল্ট অটো-ক্লেইম')}:</b> <code>{format_schedule_compact('00:02', u_lang)}</code>\n"
                                f"⚠️ <b>{L(u_lang, 'Status', 'স্ট্যাটাস')}:</b> {L(u_lang, 'Logged out / Session expired', 'লগআউট হয়েছে / সেশন এক্সপায়ার হয়েছে')}\n\n"
                                f"{L(u_lang, 'Tap <b>Login Account</b> below to connect your Ryze number and let the bot collect your rewards automatically every day.', 'আজকের ও প্রতিদিনের কয়েন স্বয়ংক্রিয়ভাবে কালেক্ট করতে নিচের <b>লগইন করুন</b> বাটনে ট্যাপ করে আপনার RYZE নম্বর দিয়ে লগইন করুন।')}"
                                "</blockquote>"
                            )
                            markup = InlineKeyboardMarkup()
                            markup.row(pbtn(L(u_lang, "🔑 Login Account", "🔑 লগইন করুন"), callback_data="start_login", style="success"))
                            markup.row(pbtn(L(u_lang, "🔕 Mute Reminders", "🔕 রিমাইন্ডার বন্ধ করুন"), callback_data="stop_notifications", style="danger"))
                            add_footer_buttons(markup, lang=u_lang, include_home=False, include_close=True)
                            render_view(u_id, remind_text, reply_markup=markup)
                            time.sleep(0.1)
                        except Exception as rem_err:
                            logger.warning("Unauth reminder error (uid=%s): %s", u_id, rem_err)
        except Exception as e:
            logger.exception("Auto claim loop exception: %s", e)

        time.sleep(45)

def sim_needs_token_refresh(u, now_ts=None):
    """Determines whether a SIM's OAuth token is near expiry or stale."""
    if not u or not u.get("refresh_token"):
        return False
    if now_ts is None:
        now_ts = time.time()
    exp = u.get("expires_at")
    if exp is not None and str(exp).strip() != "":
        try:
            exp_val = float(exp)
            if exp_val > 10_000_000_000:
                exp_val /= 1000.0
            return (exp_val - now_ts) <= 7200
        except Exception:
            pass
    last_ref = float(u.get("last_token_refresh") or 0)
    return (now_ts - last_ref) >= 12600

def token_auto_refresh_worker():
    """Smart OAuth refresher running every 30 min, refreshing only tokens near expiry."""
    time.sleep(60)  # Wait 1 minute after bot boot
    while True:
        try:
            now_ts = time.time()
            sims = [
                s for s in get_all_active_sim_accounts()
                if is_subscription_active(s, now_ts=now_ts) and sim_needs_token_refresh(s, now_ts=now_ts)
            ]
            refreshed = 0
            failed = 0
            if sims:
                with ThreadPoolExecutor(max_workers=4) as pool:
                    futures = [pool.submit(api_refresh_token, s) for s in sims]
                    for fut in as_completed(futures):
                        try:
                            res = fut.result()
                            if isinstance(res, dict) and res.get("status") == "success":
                                refreshed += 1
                            else:
                                failed += 1
                        except Exception:
                            failed += 1
                _update_metrics(
                    last_token_refresh_at=datetime.now(BST).strftime("%I:%M %p, %d %b %Y BST"),
                    last_token_refresh_ok=refreshed,
                    last_token_refresh_fail=failed,
                )
                logger.info("Smart Token Refresh cycle: %d refreshed, %d failed (checked due=%d).", refreshed, failed, len(sims))
        except Exception as e:
            logger.exception("Token auto-refresh loop exception: %s", e)
        time.sleep(1800)  # Check every 30 minutes

def api_buy_with_coin(user, pack_id, product_code, price_raw):
    payload = {
        "msisdn": normalize_msisdn(user["msisdn"]),
        "total_amount": float(price_raw),
        "order_info": [
            {
                "id": int(pack_id),
                "product_owner": "LOYALTY",
                "product_code": product_code,
                "price": float(price_raw),
                "is_auto_renew": False
            }
        ]
    }
    return ryze_api_request(user, "POST", "/api/v1/purchase-with-coin", json_data=payload)

# ================= UI & MENUS =================
def handle_user_logout(user_id, msisdn=None):
    """Logs out user_id cleanly (single-SIM per account) while preserving referral & subscription fields."""
    with get_user_lock(user_id):
        try:
            with closing(get_db_connection()) as conn:
                with conn:
                    conn.execute("DELETE FROM sim_accounts WHERE user_id = ?", (user_id,))
            save_user(
                user_id,
                _sync_sim=False,
                access_token=None,
                refresh_token=None,
                otp_token=None,
                msisdn=None,
                expires_at=None,
                state=None,
                current_coins=0,
                last_claim_coins=0,
                streak_days=0,
                total_claimed=0,
                last_claim_date=None,
                last_auto_slot=None,
                last_alert_tier=0,
                last_token_refresh=0,
                login_date=None
            )
            _sync_backup_sims(user_id, [])
        except Exception as e:
            logger.error("Error wiping tokens on logout (uid=%s, sim=%s): %s", user_id, msisdn, e)

def logout_all_non_admin_users():
    """Logs out every non-admin user in SQLite and users_backup.json while keeping ADMIN_ID active."""
    global _BACKUP_DIRTY
    cleared_ids = set()
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute("""
            SELECT user_id FROM users
            WHERE user_id != ?
              AND ((access_token IS NOT NULL AND access_token != '')
                   OR (msisdn IS NOT NULL AND msisdn != '')
                   OR (otp_token IS NOT NULL AND otp_token != '')
                   OR state IS NOT NULL
                   OR COALESCE(sub_expires_at, 0) > 0
                   OR COALESCE(admin_approved, 0) != 0)
        """, (ADMIN_ID,))
        cleared_ids.update(int(r[0]) for r in c.fetchall())
        c.execute("SELECT DISTINCT user_id FROM sim_accounts WHERE user_id != ?", (ADMIN_ID,))
        cleared_ids.update(int(r[0]) for r in c.fetchall())
        with conn:
            conn.execute("DELETE FROM sim_accounts WHERE user_id != ?", (ADMIN_ID,))
            conn.execute("""
                UPDATE users
                SET access_token = NULL,
                    refresh_token = NULL,
                    otp_token = NULL,
                    msisdn = NULL,
                    expires_at = NULL,
                    state = NULL,
                    current_coins = 0,
                    last_claim_coins = 0,
                    streak_days = 0,
                    total_claimed = 0,
                    last_claim_date = NULL,
                    last_auto_slot = NULL,
                    last_alert_tier = 0,
                    last_token_refresh = 0,
                    login_date = NULL,
                    sub_expires_at = 0,
                    admin_approved = 0
                WHERE user_id != ?
            """, (ADMIN_ID,))

    load_backup_users()
    admin_key = str(ADMIN_ID)
    with _BACKUP_LOCK:
        if isinstance(_BACKUP_CACHE, dict):
            for uid_key, rec in list(_BACKUP_CACHE.items()):
                if str(uid_key) == admin_key or not isinstance(rec, dict):
                    continue
                if rec.get("access_token") or rec.get("msisdn") or rec.get("sims") or _as_int(rec.get("sub_expires_at"), 0) > 0 or _as_int(rec.get("admin_approved"), 0) != 0:
                    try:
                        cleared_ids.add(int(uid_key))
                    except Exception:
                        pass
                rec["access_token"] = None
                rec["refresh_token"] = None
                rec["otp_token"] = None
                rec["msisdn"] = None
                rec["expires_at"] = None
                rec["state"] = None
                rec["current_coins"] = 0
                rec["last_claim_coins"] = 0
                rec["streak_days"] = 0
                rec["total_claimed"] = 0
                rec["last_claim_date"] = None
                rec["last_auto_slot"] = None
                rec["last_alert_tier"] = 0
                rec["last_token_refresh"] = 0
                rec["login_date"] = None
                rec["sub_expires_at"] = 0
                rec["admin_approved"] = 0
                rec["sims"] = []
                _BACKUP_DIRTY = True
    flush_backup_to_disk_now()
    logger.info("Reset non-admin sessions complete: cleared %d user(s); ADMIN_ID=%s preserved.", len(cleared_ids), ADMIN_ID)
    return len(cleared_ids)

def show_referral_view(chat_id, user, message_id=None, gate_notice=False, expired_notice=False, reply_to_message_id=None):
    uid = user["user_id"] if user else chat_id
    lang = get_user_lang(user)
    total, cycle, rem, sub_exp = get_referral_progress(user)
    ref_link, share_url = _build_referral_links(uid)
    is_admin = int(uid) == ADMIN_ID
    is_admin_approved = bool(user and _as_int(user.get("admin_approved"), 0) == 1)
    sub_active = is_subscription_active(user)
    is_logged_in = bool(user and user.get("access_token") and user.get("msisdn"))

    if is_admin:
        plan_line = f"🔓 <b>{L(lang, 'Plan Status', 'প্ল্যান স্ট্যাটাস')}:</b> 🟢 {L(lang, 'Admin Unlimited', 'অ্যাডমিন আনলিমিটেড')}"
    elif is_admin_approved:
        plan_line = f"🔓 <b>{L(lang, 'Plan Status', 'প্ল্যান স্ট্যাটাস')}:</b> 🟢 {L(lang, 'Admin Approved (No Referrals Needed)', 'অ্যাডমিন অনুমোদিত (রেফার ছাড়াই সক্রিয়)')}"
    elif sub_active:
        days_left = _sub_remaining_days(sub_exp)
        exp_str = _format_sub_expiry_str(sub_exp, lang)
        plan_line = (
            f"🔓 <b>{L(lang, 'Plan Status', 'প্ল্যান স্ট্যাটাস')}:</b> 🟢 {L(lang, f'Active ({days_left}d left)', f'সক্রিয় ({to_bn_digits(days_left)} দিন বাকি)')}\n"
            f"📅 <b>{L(lang, 'Valid Until', 'মেয়াদ')}:</b> <code>{esc(exp_str)}</code>"
        )
    else:
        plan_line = (
            f"🔒 <b>{L(lang, 'Plan Status', 'প্ল্যান স্ট্যাটাস')}:</b> 🔴 "
            f"{L(lang, f'Locked ({rem} more referrals needed)', f'লক করা ({to_bn_digits(rem)}টি রেফার বাকি)')}"
        )

    days_bn = to_bn_digits(SUBSCRIPTION_DAYS)
    notice_banner = ""
    if expired_notice:
        notice_banner = (
            f"⏰ <b>{L(lang, f'Your {SUBSCRIPTION_DAYS}-day subscription expired and your account was logged out.', f'আপনার {days_bn} দিনের সাবস্ক্রিপশন শেষ হওয়ায় অ্যাকাউন্ট লগআউট হয়েছে।')}</b>\n"
            f"{L(lang, f'Invite {rem} more friend(s) below to unlock another {SUBSCRIPTION_DAYS} days!', f'আবার {days_bn} দিনের জন্য আনলক করতে আরও {to_bn_digits(rem)} জন বন্ধুকে রেফার করুন!')}\n\n"
        )
    elif gate_notice and not sub_active:
        notice_banner = (
            f"🔒 <b>{L(lang, f'Login requires {REQUIRED_REFERRALS} verified referrals ({cycle}/{REQUIRED_REFERRALS} done).', f'নম্বর লগইন করতে {to_bn_digits(REQUIRED_REFERRALS)}টি ভেরিফাইড রেফার লাগবে ({to_bn_digits(cycle)}/{to_bn_digits(REQUIRED_REFERRALS)} সম্পন্ন)।')}</b>\n\n"
        )

    text = build_header(f"👥 <b>REFERRAL & {SUBSCRIPTION_DAYS}-DAY PLAN</b>", f"👥 <b>রেফারেল ও {days_bn}-দিনের প্ল্যান</b>", lang) + notice_banner + (
        f"<blockquote>"
        f"{plan_line}\n"
        f"👥 <b>{L(lang, 'Current Cycle', 'বর্তমান টার্গেট')}:</b> <code>{cycle}/{REQUIRED_REFERRALS}</code> "
        f"<i>({L(lang, f'{rem} left', f'{to_bn_digits(rem)} বাকি')})</i>\n"
        f"📊 <b>{L(lang, 'Total Verified Referrals', 'মোট ভেরিফাইড রেফার')}:</b> <code>{total}</code>\n\n"
        f"📌 <b>{L(lang, 'Your Personal Referral Link', 'আপনার ব্যক্তিগত রেফারেল লিংক')}:</b>\n"
        f"<code>{esc(ref_link)}</code>"
        f"</blockquote>\n\n"
        f"💡 <i>{L(lang, f'Referrals count only after your friend starts the bot and joins all {len(REQUIRED_CHANNELS)} channels. Every {REQUIRED_REFERRALS} referrals unlocks {SUBSCRIPTION_DAYS} days (3 months) of Login & Auto-Claim.', f'আপনার বন্ধু বট স্টার্ট করে {to_bn_digits(len(REQUIRED_CHANNELS))}টি চ্যানেলে জয়েন করলেই রেফারেল গণ্য হবে। প্রতি {to_bn_digits(REQUIRED_REFERRALS)}টি রেফারে {days_bn} দিনের (৩ মাস) লগইন ও অটো-ক্লেইম পাবেন।')}</i>"
    )

    markup = InlineKeyboardMarkup()
    markup.row(pbtn(L(lang, "🚀 Share Referral Link", "🚀 রেফারেল লিংক শেয়ার করুন"), url=share_url, style="success"))
    markup.row(pbtn(L(lang, "🔄 Refresh Progress", "🔄 প্রোগ্রেস রিফ্রেশ"), callback_data="refer_menu", style="primary"))
    if sub_active and not is_logged_in:
        markup.row(pbtn(L(lang, "🔑 Login Ryze Account", "🔑 Ryze অ্যাকাউন্ট লগইন"), callback_data="start_login", style="success"))
    add_footer_buttons(markup, lang=lang)
    render_view(chat_id, text, reply_markup=markup, message_id=message_id, reply_to_message_id=reply_to_message_id)

def _render_single_login_blocked(chat_id, user, message_id=None, reply_to_message_id=None):
    lang = get_user_lang(user)
    phone = esc((user or {}).get("msisdn") or "N/A")
    text = build_header("📱 <b>SINGLE NUMBER LIMIT</b>", "📱 <b>এক অ্যাকাউন্টে একটিই নম্বর</b>", lang) + (
        f"<blockquote>"
        f"⚠️ <b>{L(lang, 'Already Logged In!', 'ইতিমধ্যেই একটি নম্বর লগইন আছে!')}</b>\n\n"
        f"{L(lang, f'Only 1 Ryze phone number is allowed per Telegram account. Active number: <code>{phone}</code>.', f'একটি টেলিগ্রাম অ্যাকাউন্টে শুধু ১টি Ryze নম্বর লগইন করা যায়। বর্তমান নম্বর: <code>{phone}</code>।')}\n\n"
        f"{L(lang, 'Please /logout first if you want to log in with a different number.', 'অন্য নম্বর লগইন করতে চাইলে আগে /logout করুন।')}"
        f"</blockquote>"
    )
    markup = InlineKeyboardMarkup()
    markup.row(pbtn(L(lang, "🚪 Logout Current Number", "🚪 বর্তমান নম্বর লগআউট"), callback_data="logout_prompt", style="danger"))
    add_footer_buttons(markup, lang=lang)
    render_view(chat_id, text, reply_markup=markup, message_id=message_id, reply_to_message_id=reply_to_message_id)

def _ensure_logged_in_and_subscribed(chat_id, user_id, user, message_id=None):
    """Verifies user is logged in AND (for non-admin) still within active 30-day pass."""
    if not user or not user.get("access_token"):
        send_login_required(chat_id, message_id=message_id, user_id=user_id, user=user)
        return False
    if not is_subscription_active(user):
        handle_user_logout(user_id)
        fresh = get_user(user_id)
        show_referral_view(chat_id, fresh, message_id=message_id, expired_notice=True)
        return False
    return True

def send_login_required(chat_id, message_id=None, user_id=None, user=None):
    target_uid = user_id if user_id is not None else chat_id
    if user is None:
        user = get_user(target_uid)
    if not is_subscription_active(user):
        show_referral_view(chat_id, user, message_id=message_id, gate_notice=True)
        return
    lang = get_user_lang(user)
    text = build_header("📱 <b>RYZE AUTOMATION HUB</b>", "📱 <b>RYZE অটোমেশন হাব</b>", lang) + (
        "<blockquote>"
        f"⚠️ <b>{L(lang, 'Login Required', 'লগইন প্রয়োজন')}</b>\n\n"
        f"{L(lang, 'Please log in with your Ryze number first to use this feature.', 'এই ফিচারটি ব্যবহার করতে প্রথমে আপনার Ryze নম্বর দিয়ে লগইন করুন।')}\n"
        f"{L(lang, 'All your coins and balances will sync automatically.', 'আপনার সব কয়েন ও ব্যালেন্স স্বয়ংক্রিয়ভাবে সিঙ্ক হবে।')}"
        "</blockquote>\n\n"
        f"👉 {L(lang, 'Tap <b>Login Account</b> below or type /login to get started.', 'শুরু করতে নিচের <b>লগইন করুন</b> বাটনে ট্যাপ করুন অথবা /login লিখুন।')}"
    )
    markup = InlineKeyboardMarkup()
    markup.row(pbtn(L(lang, "🔑 Login Account", "🔑 লগইন করুন"), callback_data="start_login", style="success"))
    add_footer_buttons(markup, lang=lang)
    render_view(chat_id, text, reply_markup=markup, message_id=message_id)

def build_main_menu(user=None):
    markup = InlineKeyboardMarkup()
    is_logged_in = bool(user and user.get("access_token"))
    lang = get_user_lang(user)
    uid = (user or {}).get("user_id") or 0

    if is_logged_in:
        markup.row(pbtn(
            L(lang, "🎁 Claim Daily Rewards & Spins", "🎁 দৈনিক কয়েন ও স্পিন ক্লেইম"),
            callback_data="claim_daily_coins",
            style="success"
        ))
        markup.row(
            pbtn(L(lang, "📊 Balance & Usage", "📊 ব্যালেন্স ও ডাটা"), callback_data="my_balance", style="primary"),
            pbtn(L(lang, "🛒 Coin Store", "🛒 কয়েন স্টোর"), callback_data="coins_buy_menu", style="primary")
        )
        markup.row(
            pbtn(L(lang, "⏰ Auto-Claim", "⏰ অটো-ক্লেইম"), callback_data="autoclaim_menu", style="primary"),
            pbtn(L(lang, "👥 Refer & Plan", "👥 রেফার ও প্ল্যান"), callback_data="refer_menu", style="primary")
        )
        markup.row(pbtn(L(lang, "🚪 Logout", "🚪 লগআউট"), callback_data="logout_prompt", style="danger"))
    elif is_subscription_active(user):
        markup.row(pbtn(
            L(lang, "🔑 Login Ryze Account", "🔑 Ryze অ্যাকাউন্ট লগইন"),
            callback_data="start_login",
            style="success"
        ))
        markup.row(pbtn(
            L(lang, "👥 Refer & Plan", "👥 রেফার ও প্ল্যান"),
            callback_data="refer_menu",
            style="primary"
        ))
    else:
        _total, cycle, rem, _exp = get_referral_progress(user)
        _ref_link, share_url = _build_referral_links(uid)
        markup.row(pbtn(
            L(lang, "🚀 Share Invite Link", "🚀 ইনভাইট লিংক শেয়ার করুন"),
            url=share_url,
            style="success"
        ))
        markup.row(pbtn(
            L(lang, f"🔄 Check Referrals ({cycle}/{REQUIRED_REFERRALS})", f"🔄 রেফারেল দেখুন ({to_bn_digits(cycle)}/{to_bn_digits(REQUIRED_REFERRALS)})"),
            callback_data="refer_menu",
            style="primary"
        ))
        markup.row(pbtn(
            L(lang, f"🔒 Login ({rem} Referrals Left)", f"🔒 লগইন ({to_bn_digits(rem)}টি রেফার বাকি)"),
            callback_data="start_login",
            style="primary"
        ))
    return markup

def show_autoclaim_view(chat_id, user, message_id=None):
    lang = get_user_lang(user)
    is_enabled = user.get("auto_claim", 1) != 0
    status_badge = L(lang, "🟢 Active", "🟢 চালু আছে") if is_enabled else L(lang, "⏸️ Paused (OFF)", "⏸️ বন্ধ আছে")
    claim_times = user.get("claim_times") or "00:02"
    times_list = [t.strip() for t in claim_times.split(",") if t.strip()]
    t1 = times_list[0] if times_list else "00:02"

    last_run = user.get("last_auto_claim") or L(lang, "Not run automatically yet", "এখনো অটোমেটিক রান হয়নি")
    if "," in str(last_run):
        last_run = str(last_run).split(",")[-1].strip()

    sched_human = format_time_human(t1, lang)
    sched_compact = format_schedule_compact(t1, lang)
    note_txt = (
        f"<i>(প্রতিদিন ১ বার {sched_compact} সময়ে আপনার অ্যাকাউন্টে অটো-ক্লেইম চলবে)</i>"
        if lang == "bn"
        else f"<i>(Runs once daily at {sched_compact} while auto-claim is active)</i>"
    )

    d_left = _sub_remaining_days(user.get("sub_expires_at"))
    sub_exp_str = _format_sub_expiry_str(user.get("sub_expires_at"), lang)
    sub_badge = (
        f"🟢 {L(lang, 'Admin Unlimited', 'অ্যাডমিন আনলিমিটেড')}"
        if int(user.get("user_id") or 0) == ADMIN_ID
        else (
            f"🟢 {L(lang, 'Admin Approved', 'অ্যাডমিন অনুমোদিত')}"
            if _as_int(user.get("admin_approved"), 0) == 1
            else f"🟢 {L(lang, f'{d_left}d left', f'{to_bn_digits(d_left)} দিন বাকি')} (<code>{esc(sub_exp_str)}</code>)"
        )
    )
    text = build_header("⏰ <b>DAILY AUTO-CLAIM SCHEDULER</b>", "⏰ <b>ডেইলি অটো-ক্লেইম সেটিংস</b>", lang) + (
        f"📱 <b>{L(lang, 'SIM', 'সিম নম্বর')}:</b> <code>{esc(user.get('msisdn', 'N/A'))}</code>\n"
        f"⚙️ <b>{L(lang, 'Status', 'স্ট্যাটাস')}:</b> {status_badge}\n"
        f"📅 <b>{L(lang, 'Subscription', 'সাবস্ক্রিপশন')}:</b> {sub_badge}\n"
        f"🕒 <b>{L(lang, 'Last Auto-Run', 'শেষ অটো-রান')}:</b> <code>{esc(last_run)}</code>\n\n"
        f"<blockquote>"
        f"📅 <b>{L(lang, 'Scheduled Time', 'নির্ধারিত সময়')}:</b>\n"
        f" • {sched_human}\n"
        f"{note_txt}"
        f"</blockquote>\n\n"
        f"✨ <b>{L(lang, 'Select an option:', 'একটি অপশন বেছে নিন:')}</b>"
    )
    markup = InlineKeyboardMarkup()
    markup.row(pbtn(
        L(lang, "▶️ Run Auto-Claim Now", "▶️ এখনই অটো-ক্লেইম চালান"),
        callback_data="autoclaim_run_now",
        style="success"
    ))
    markup.row(
        pbtn(L(lang, "🕒 Change Time", "🕒 সময় পরিবর্তন"), callback_data="autoclaim_pick_t1", style="primary"),
        pbtn(
            L(lang, "⏸️ Pause Auto-Claim", "⏸️ বন্ধ করুন") if is_enabled else L(lang, "▶️ Enable Auto-Claim", "▶️ চালু করুন"),
            callback_data="autoclaim_disable" if is_enabled else "autoclaim_enable",
            style="danger" if is_enabled else "success"
        )
    )
    markup.row(pbtn(
        L(lang, "🔄 Reset Default (12:02 AM)", "🔄 ডিফল্ট সময় (রাত ১২:০২)"),
        callback_data="autoclaim_reset_default",
        style="primary"
    ))
    add_footer_buttons(markup, lang=lang)
    render_view(chat_id, text, reply_markup=markup, message_id=message_id)

def show_autoclaim_picker(chat_id, user, message_id=None):
    lang = get_user_lang(user)
    claim_times = user.get("claim_times") or "00:02"
    current_slot = claim_times.split(",")[0].strip() if claim_times else "00:02"

    markup = InlineKeyboardMarkup(row_width=2)
    buttons = []
    for slot_val, label_en, label_bn in AUTO_CLAIM_PRESETS:
        base_label = label_bn if lang == "bn" else label_en
        btn_label = f"✅ {base_label}" if current_slot == slot_val else base_label
        buttons.append(pbtn(
            btn_label,
            callback_data=f"set_slot_1_{slot_val}",
            style="success" if current_slot == slot_val else "primary"
        ))
    for i in range(0, len(buttons), 2):
        markup.row(*buttons[i:i + 2])
    markup.row(pbtn(
        L(lang, "✍️ Enter Custom Time (HH:MM)", "✍️ কাস্টম সময় লিখুন (HH:MM)"),
        callback_data="prompt_custom_time_1",
        style="primary"
    ))
    add_footer_buttons(markup, lang=lang, back_callback="autoclaim_menu")

    text = build_header("🕒 <b>CHOOSE AUTO-CLAIM TIME</b>", "🕒 <b>অটো-ক্লেইমের সময় বেছে নিন</b>", lang) + (
        "<blockquote>"
        f"📅 <b>{L(lang, 'Current Schedule', 'বর্তমান সময়')}:</b> {format_time_human(current_slot, lang)}\n\n"
        f"{L(lang, 'Select a preset BST time below or tap <b>Enter Custom Time</b>.', 'নিচের যেকোনো সময় বেছে নিন অথবা <b>কাস্টম সময় লিখুন</b> বাটনে ট্যাপ করুন।')}"
        "</blockquote>"
    )
    render_view(chat_id, text, reply_markup=markup, message_id=message_id)

def get_session_expired_text(lang="en"):
    return build_header("⚠️ <b>LOGIN SESSION EXPIRED</b>", "⚠️ <b>লগইন সেশন এক্সপায়ার হয়েছে</b>", lang) + (
        "<blockquote>"
        f"📌 {L(lang, 'Logging into the official Ryze/MyBL app or a token expiry invalidated this bot session.', 'অফিসিয়াল Ryze/MyBL অ্যাপে লগইন করায় বা সিকিউরিটি কারণে এই সেশনটি এক্সপায়ার হয়েছে।')}\n"
        f"💰 <b>{L(lang, 'Security', 'নিরাপত্তা')}:</b> {L(lang, 'All your earned coins and balances in Ryze remain 100% safe.', 'আপনার অর্জিত সব কয়েন ও ব্যালেন্স Ryze অ্যাকাউন্টে ১০০% সুরক্ষিত আছে।')}"
        "</blockquote>\n\n"
        f"👉 {L(lang, 'Tap <b>Login Account</b> below or type /login to reconnect.', 'পুনরায় সংযুক্ত হতে নিচের <b>লগইন করুন</b> বাটনে ট্যাপ করুন অথবা /login লিখুন।')}"
    )

def send_session_expired(chat_id, message_id=None, user_id=None, user=None, expired_msisdn=None):
    target_uid = user_id if user_id is not None else chat_id
    if user is None:
        user = get_user(target_uid)
    lang = get_user_lang(user)
    target_msisdn = expired_msisdn or (user.get("msisdn") if user else None)
    try:
        _expire_sim_credentials(target_uid, target_msisdn)
    except Exception:
        pass
    markup = InlineKeyboardMarkup()
    markup.row(pbtn(L(lang, "🔑 Login Account", "🔑 আবার লগইন করুন"), callback_data="start_login", style="success"))
    add_footer_buttons(markup, lang=lang)
    render_view(chat_id, get_session_expired_text(lang), reply_markup=markup, message_id=message_id)

def _ensure_login_flow_eligible(
    chat_id,
    user_id,
    user,
    message_id=None,
    call_id=None,
    reply_to_message_id=None,
    check_pending_refs=True,
):
    """Checks 1-SIM login limit and active access; clears stale OTP state and renders gate if blocked."""
    lang = get_user_lang(user)

    def _ans(msg_txt):
        if call_id:
            try:
                ui_answer(call_id, msg_txt, show_alert=True)
            except Exception:
                pass

    if user and user.get("access_token") and user.get("msisdn"):
        if user.get("state") is not None or user.get("otp_token") is not None:
            save_user(user_id, _sync_sim=False, state=None, otp_token=None)
            user = get_user(user_id)
        _ans(L(lang, "Already logged in (1 number limit)!", "ইতিমধ্যে একটি নম্বর লগইন আছে!"))
        _render_single_login_blocked(chat_id, user, message_id=message_id, reply_to_message_id=reply_to_message_id)
        return False, user

    if check_pending_refs and not is_subscription_active(user):
        verify_pending_referrals(ref_id=user_id)
        user = get_user(user_id)

    if not is_subscription_active(user):
        if user and (user.get("state") is not None or user.get("otp_token") is not None):
            save_user(user_id, _sync_sim=False, state=None, otp_token=None)
            user = get_user(user_id)
        _total, cycle, rem, _exp = get_referral_progress(user)
        _ans(
            L(
                lang,
                f"Invite {rem} more friend(s) to unlock login ({cycle}/{REQUIRED_REFERRALS})!",
                f"লগইন আনলক করতে আরও {to_bn_digits(rem)}টি রেফার প্রয়োজন ({to_bn_digits(cycle)}/{to_bn_digits(REQUIRED_REFERRALS)})!",
            )
        )
        show_referral_view(
            chat_id,
            user or {"user_id": user_id, "language": lang},
            message_id=message_id,
            gate_notice=True,
            reply_to_message_id=reply_to_message_id,
        )
        return False, user

    return True, user

def show_login_prompt(chat_id, user, message_id=None, reply_to_message_id=None):
    target_uid = user["user_id"] if user else chat_id
    ok, user = _ensure_login_flow_eligible(
        chat_id,
        target_uid,
        user,
        message_id=message_id,
        reply_to_message_id=reply_to_message_id,
        check_pending_refs=False,
    )
    if not ok:
        return
    lang = get_user_lang(user)
    save_user(target_uid, _sync_sim=False, state="WAITING_MSISDN", otp_token=None)
    markup = InlineKeyboardMarkup()
    markup.row(
        pbtn(L(lang, "🏠 Main Menu", "🏠 মূল মেনু"), callback_data="main_menu", style="primary"),
        pbtn(L(lang, "❌ Cancel", "❌ বাতিল"), callback_data="main_menu", style="danger")
    )
    text = build_header("🔑 <b>LOGIN RYZE ACCOUNT</b>", "🔑 <b>RYZE অ্যাকাউন্ট লগইন</b>", lang) + (
        "<blockquote>"
        f"📱 {L(lang, 'Please send your 11-digit Ryze phone number:', 'দয়া করে আপনার ১১-সংখ্যার Ryze মোবাইল নম্বরটি লিখুন:')}\n"
        f"<i>({L(lang, 'Example', 'উদাহরণ')}: <code>019xxxxxxxx</code> {L(lang, 'or', 'বা')} <code>014xxxxxxxx</code>)</i>"
        "</blockquote>"
    )
    render_view(chat_id, text, reply_markup=markup, message_id=message_id, reply_to_message_id=reply_to_message_id)

def show_logout_prompt(chat_id, user, message_id=None, reply_to_message_id=None):
    lang = get_user_lang(user)
    phone = esc(user.get("msisdn", "N/A"))
    text = build_header("⚠️ <b>CONFIRM LOGOUT</b>", "⚠️ <b>লগআউট নিশ্চিত করুন</b>", lang) + (
        "<blockquote>"
        f"{L(lang, f'Are you sure you want to log out from your Ryze account (<code>{phone}</code>)?', f'আপনি কি নিশ্চিত যে আপনার Ryze অ্যাকাউন্ট (<code>{phone}</code>) থেকে লগআউট করতে চান?')}\n\n"
        f"{L(lang, 'Auto-claim will pause and local bot streak counters will be cleared (your coins stay safe in Ryze).', 'লগআউট করলে অটো-ক্লেইম বন্ধ হয়ে যাবে এবং বটের লোকাল স্ট্রিক/হিস্ট্রি মুছে যাবে (তবে Ryze অ্যাপে থাকা আপনার কয়েন সুরক্ষিত থাকবে)।')}"
        "</blockquote>"
    )
    markup = InlineKeyboardMarkup()
    markup.row(pbtn(L(lang, "✅ Yes, Logout", "✅ হ্যাঁ, লগআউট করুন"), callback_data="logout_confirmed", style="danger"))
    markup.row(pbtn(L(lang, "❌ Cancel", "❌ বাতিল"), callback_data="main_menu", style="primary"))
    render_view(chat_id, text, reply_markup=markup, message_id=message_id, reply_to_message_id=reply_to_message_id)

# ================= BOT HANDLERS =================
@bot.message_handler(commands=["logout"])
def cmd_logout(message):
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id
    user = get_user(user_id)
    if not _ensure_logged_in_and_subscribed(message.chat.id, user_id, user):
        return
    show_logout_prompt(message.chat.id, user, reply_to_message_id=message.message_id)

@bot.message_handler(commands=["login"])
def cmd_login(message):
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id
    user = get_user(user_id)
    if not user:
        save_user(user_id, first_name=message.from_user.first_name, username=message.from_user.username)
        user = get_user(user_id)
    if not is_subscription_active(user):
        verify_pending_referrals(ref_id=user_id)
        user = get_user(user_id)
    show_login_prompt(message.chat.id, user, reply_to_message_id=message.message_id)

@bot.message_handler(commands=["refer", "invite", "ref"])
def cmd_refer(message):
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id
    verify_pending_referrals(ref_id=user_id)
    user = get_user(user_id)
    if not user:
        save_user(user_id, _sync_sim=False, first_name=message.from_user.first_name, username=message.from_user.username)
        user = get_user(user_id)
    show_referral_view(message.chat.id, user, reply_to_message_id=message.message_id)

def _days_until_expiry(exp_str):
    """Parses expiry date strings from Ryze /api/v1/me and returns remaining integer days in BST."""
    raw = str(exp_str or "").strip()
    if not raw:
        return None
    date_part = raw.split("T")[0].split(" ")[0].strip()
    for candidate, fmt in (
        (date_part, "%Y-%m-%d"),
        (date_part, "%d-%m-%Y"),
        (date_part, "%d/%m/%Y"),
        (raw, "%d %b %Y"),
        (raw, "%d %B %Y"),
    ):
        try:
            dt = datetime.strptime(candidate, fmt).date()
            today_d = datetime.now(BST).date()
            return (dt - today_d).days
        except Exception:
            continue
    return None

def show_coin_balance_view(chat_id, user, message_id=None):
    lang = get_user_lang(user)
    me_res = api_get_me(user)
    loyalty_res = api_get_loyalty_profile(user)

    if is_auth_error(me_res) or is_auth_error(loyalty_res):
        send_session_expired(chat_id, message_id, user_id=user.get("user_id"), user=user)
        return

    mobile_bal = 0.0
    data_bal = 0.0
    voice_bal = 0
    sms_bal = 0
    pkg_name = "Ryze Prepaid"
    exp_date = ""

    me_data = _as_dict(_as_dict(me_res).get("data"))
    if _as_dict(me_res).get("status") == "success" and me_data:
        profile = _as_dict(me_data.get("profile"))
        pkg_name = profile.get("package_name") or "Ryze Prepaid"
        balance_info = _as_dict(me_data.get("balance_info"))
        rem_bal = _as_dict(balance_info.get("remaining_balance"))

        mobile_bal = _as_float(rem_bal.get("mobile_balance"), 0.0)
        data_bal = _as_float(rem_bal.get("data_balance"), 0.0)
        voice_bal = _as_int(rem_bal.get("voice_balance"), 0)
        sms_bal = _as_int(rem_bal.get("sms_balance"), 0)

        exp_date = (
            balance_info.get("expire_date")
            or balance_info.get("expiry_date")
            or profile.get("expire_date")
            or profile.get("expiry_date")
            or ""
        )

    if data_bal >= 1024:
        gb_bal = data_bal / 1024.0
        data_str = f"<b>{data_bal:,.1f} MB</b> (<code>{gb_bal:.2f} GB</code>)"
    else:
        data_str = f"<b>{data_bal:,.1f} MB</b>"

    coins = _as_int(user.get("current_coins"), 0)
    slab = "Silver"
    l_data = _as_dict(_as_dict(loyalty_res).get("data"))
    if _as_dict(loyalty_res).get("status") == "success" and l_data:
        coins = _as_int(l_data.get("available_point"), coins)
        slab = l_data.get("slab") or "Silver"
        save_user(user["user_id"], current_coins=coins)

    claim_times = user.get("claim_times") or "00:02"
    times_list = [t.strip() for t in claim_times.split(",") if t.strip()]
    t1 = times_list[0] if times_list else "00:02"
    is_enabled = user.get("auto_claim", 1) != 0
    auto_str = (
        f"🟢 {L(lang, 'Active', 'চালু')} <i>({format_schedule_compact(t1, lang)})</i>"
        if is_enabled
        else f"⏸️ {L(lang, 'Paused', 'বন্ধ')} <i>({format_schedule_compact(t1, lang)})</i>"
    )

    expiry_warning = ""
    if exp_date:
        days_left = _days_until_expiry(exp_date)
        if days_left is not None and days_left <= 2:
            if days_left < 0:
                expiry_warning = f"\n⚠️ <i>{L(lang, 'Pack/validity has expired! Recharge or exchange coins for MB.', 'প্যাক/মেয়াদ শেষ হয়ে গেছে! রিচার্জ করুন বা কয়েন দিয়ে এমবি নিন।')}</i>"
            elif days_left == 0:
                expiry_warning = f"\n⚠️ <i>{L(lang, 'Expires today! Check Coin Store or Ryze Packs before expiry.', 'আজই মেয়াদ শেষ! মেয়াদ শেষ হওয়ার আগে কয়েন স্টোর বা প্যাক দেখুন।')}</i>"
            else:
                expiry_warning = f"\n⚠️ <i>{L(lang, f'Expiring soon ({days_left} day(s) left)! Extend with a Coin Store pack or offer.', f'মেয়াদ শীঘ্রই শেষ হচ্ছে (মাত্র {to_bn_digits(days_left)} দিন বাকি)! কয়েন স্টোর বা অফার থেকে প্যাক নিন।')}</i>"

    reply = build_header("📊 <b>ACCOUNT BALANCE & USAGE</b>", "📊 <b>অ্যাকাউন্ট ব্যালেন্স ও ডাটা</b>", lang) + (
        f"📱 <b>{L(lang, 'SIM', 'সিম নম্বর')}:</b> <code>{esc(user.get('msisdn', 'N/A'))}</code> <i>({esc(pkg_name)})</i>\n\n"
        f"<blockquote>"
        f"💰 <b>{L(lang, 'Main Balance', 'মূল ব্যালেন্স')}:</b> <code>{mobile_bal:.2f} BDT</code>\n"
        f"🌐 <b>{L(lang, 'Internet Data', 'ইন্টারনেট ডাটা')}:</b> {data_str}\n"
        f"📞 <b>{L(lang, 'Voice Minutes', 'ভয়েস মিনিট')}:</b> <code>{voice_bal} {L(lang, 'Mins', 'মিনিট')}</code>\n"
        f"💬 <b>{L(lang, 'SMS', 'এসএমএস')}:</b> <code>{sms_bal} SMS</code>\n"
        f"🪙 <b>{L(lang, 'Ryze Coins', 'Ryze কয়েন')}:</b> <code>{coins:,}</code> <i>({esc(slab)})</i>\n"
        f"🔥 <b>{L(lang, 'Daily Streak', 'ডেইলি স্ট্রিক')}:</b> <code>{user.get('streak_days', 0)} {L(lang, 'Days', 'দিন')}</code>\n"
        f"⏰ <b>{L(lang, 'Auto-Claim', 'অটো-ক্লেইম')}:</b> {auto_str}"
    )
    if exp_date:
        warn_tag = " ⚠️" if expiry_warning else ""
        reply += f"\n⏳ <b>{L(lang, 'Validity', 'মেয়াদ')}:</b> <code>{esc(exp_date)}</code>{warn_tag}{expiry_warning}"
    reply += (
        f"</blockquote>\n\n"
        f"✨ <b>{L(lang, 'Select an option:', 'একটি অপশন বেছে নিন:')}</b>"
    )

    markup = InlineKeyboardMarkup()
    markup.row(pbtn(
        L(lang, "🎁 Claim Daily Rewards & Spins", "🎁 দৈনিক কয়েন ও স্পিন ক্লেইম"),
        callback_data="claim_daily_coins",
        style="success"
    ))
    markup.row(
        pbtn(L(lang, "🛒 Coin Store", "🛒 কয়েন স্টোর"), callback_data="coins_buy_menu", style="primary"),
        pbtn(L(lang, "🔄 Refresh", "🔄 রিফ্রেশ"), callback_data="my_balance", style="primary")
    )
    add_footer_buttons(markup, lang=lang)
    render_view(chat_id, reply, reply_markup=markup, message_id=message_id)

def show_coins_menu_view(chat_id, user, message_id=None, reply_to_message_id=None):
    lang = get_user_lang(user)
    loyalty_res = api_get_loyalty_profile(user)
    if is_auth_error(loyalty_res):
        send_session_expired(chat_id, message_id, user_id=user.get("user_id"), user=user)
        return
    coins = _as_int(user.get("current_coins"), 0)
    slab = "Silver"
    l_data = _as_dict(_as_dict(loyalty_res).get("data"))
    if _as_dict(loyalty_res).get("status") == "success" and l_data:
        coins = _as_int(l_data.get("available_point"), coins)
        slab = l_data.get("slab") or "Silver"
        save_user(user["user_id"], current_coins=coins)

    text = build_header("🪙 <b>RYZE COINS PROFILE</b>", "🪙 <b>RYZE কয়েন প্রোফাইল</b>", lang) + (
        "<blockquote>"
        f"🪙 <b>{L(lang, 'Ryze Coins Balance', 'Ryze কয়েন ব্যালেন্স')}:</b> <code>{coins:,}</code> Coins\n"
        f"🏆 <b>{L(lang, 'Loyalty Tier', 'লয়্যালটি লেভেল')}:</b> <code>{esc(slab)}</code>"
        "</blockquote>\n\n"
        f"✨ <b>{L(lang, 'Select an option:', 'একটি অপশন বেছে নিন:')}</b>"
    )
    markup = InlineKeyboardMarkup()
    markup.row(pbtn(
        L(lang, "🎁 Claim Daily Rewards & Spins", "🎁 দৈনিক কয়েন ও স্পিন ক্লেইম"),
        callback_data="claim_daily_coins",
        style="success"
    ))
    markup.row(
        pbtn(L(lang, "🛒 Exchange Coin Store", "🛒 কয়েন স্টোর"), callback_data="coins_buy_menu", style="primary"),
        pbtn(L(lang, "📊 Full Balance", "📊 পূর্ণ ব্যালেন্স"), callback_data="my_balance", style="primary")
    )
    add_footer_buttons(markup, lang=lang)
    render_view(chat_id, text, reply_markup=markup, message_id=message_id, reply_to_message_id=reply_to_message_id)

def show_coin_store_view(chat_id, user, message_id=None, reply_to_message_id=None):
    lang = get_user_lang(user)
    loyalty_res = api_get_loyalty_profile(user)
    if is_auth_error(loyalty_res):
        send_session_expired(chat_id, message_id, user_id=user.get("user_id"), user=user)
        return
    l_data = _as_dict(_as_dict(loyalty_res).get("data"))
    coins = _as_int(l_data.get("available_point"), _as_int(user.get("current_coins"), 0)) if _as_dict(loyalty_res).get("status") == "success" else _as_int(user.get("current_coins"), 0)
    if _as_dict(loyalty_res).get("status") == "success":
        save_user(user["user_id"], current_coins=coins)

    packs = get_coin_packs()
    markup = InlineKeyboardMarkup()
    for pack_id, _p_code, price_raw, name, val_en, val_bn in packs:
        price_int = int(price_raw)
        affordable = coins >= price_int
        icon = "✅" if affordable else "🔒"
        val_txt = val_bn if lang == "bn" else val_en
        label = f"{icon} {name} — {price_int:,} Coins ({val_txt})"
        markup.row(pbtn(label, callback_data=f"buy_coin_{pack_id}", style="success" if affordable else "primary"))
    add_footer_buttons(markup, lang=lang, back_callback="coins_menu", back_label=L(lang, "🪙 Coins", "🪙 কয়েন"))

    text = build_header("🛒 <b>EXCHANGE COIN STORE</b>", "🛒 <b>কয়েন এক্সচেঞ্জ স্টোর</b>", lang) + (
        "<blockquote>"
        f"📱 <b>{L(lang, 'SIM', 'সিম নম্বর')}:</b> <code>{esc(user.get('msisdn', 'N/A'))}</code>\n"
        f"💰 <b>{L(lang, 'Available Coins', 'বর্তমান কয়েন')}:</b> <code>{coins:,} Coins</code>\n\n"
        f"💡 <i>{L(lang, '✅ = Enough coins | 🔒 = Need more coins. Tap any pack to review before confirming.', '✅ = কেনার মতো কয়েন আছে | 🔒 = কয়েন কম আছে। কনফার্ম করার আগে বিস্তারিত দেখতে যেকোনো প্যাকে ট্যাপ করুন।')}</i>"
        "</blockquote>\n\n"
        f"✨ <b>{L(lang, 'Select Package:', 'প্যাকেজ বেছে নিন:')}</b>"
    )
    render_view(chat_id, text, reply_markup=markup, message_id=message_id, reply_to_message_id=reply_to_message_id)

def show_buy_confirm_view(chat_id, user, pack_id, call_id=None, message_id=None):
    lang = get_user_lang(user)
    pack_map = get_coin_pack_map()
    if pack_id not in pack_map:
        if call_id:
            ui_answer(call_id, L(lang, "Unknown pack!", "অজানা প্যাকেজ!"), show_alert=True)
        return
    _pid, _pcode, price_raw, name, val_en, val_bn = pack_map[pack_id]
    price_int = int(price_raw)
    val_txt = val_bn if lang == "bn" else val_en

    loyalty_res = api_get_loyalty_profile(user)
    if is_auth_error(loyalty_res):
        if call_id:
            ui_answer(call_id, L(lang, "Session expired, please log in!", "সেশন এক্সপায়ার হয়েছে, আবার লগইন করুন!"), show_alert=True)
        send_session_expired(chat_id, message_id, user_id=user.get("user_id"), user=user)
        return
    l_data = _as_dict(_as_dict(loyalty_res).get("data"))
    coins = _as_int(l_data.get("available_point"), _as_int(user.get("current_coins"), 0)) if _as_dict(loyalty_res).get("status") == "success" else _as_int(user.get("current_coins"), 0)
    if _as_dict(loyalty_res).get("status") == "success":
        save_user(user["user_id"], current_coins=coins)

    if coins < price_int:
        missing = price_int - coins
        if call_id:
            ui_answer(
                call_id,
                L(
                    lang,
                    f"⚠️ Not enough coins for {name}!\nYou have {coins:,} Coins and need {missing:,} more Coins.",
                    f"⚠️ {name} নেওয়ার জন্য যথেষ্ট কয়েন নেই!\nআপনার আছে {coins:,} কয়েন, আরও {missing:,} কয়েন প্রয়োজন।"
                ),
                show_alert=True
            )
        return

    if call_id:
        try:
            ui_answer(call_id)
        except Exception:
            pass

    remaining = coins - price_int
    text = build_header("🛒 <b>CONFIRM COIN EXCHANGE</b>", "🛒 <b>এক্সচেঞ্জ নিশ্চিত করুন</b>", lang) + (
        "<blockquote>"
        f"📦 <b>{L(lang, 'Package', 'প্যাকেজ')}:</b> <code>{esc(name)} ({esc(val_txt)})</code>\n"
        f"💸 <b>{L(lang, 'Cost', 'খরচ')}:</b> <code>{price_int:,} Coins</code>\n"
        f"💰 <b>{L(lang, 'Current Balance', 'বর্তমান ব্যালেন্স')}:</b> <code>{coins:,} Coins</code>\n"
        f"🪙 <b>{L(lang, 'Balance After', 'কেনার পর বাকি থাকবে')}:</b> <code>{remaining:,} Coins</code>"
        "</blockquote>\n\n"
        f"⚠️ <i>{L(lang, 'Confirm below to immediately redeem this package on your SIM.', 'আপনার সিমে প্যাকেজটি চালু করতে নিচে নিশ্চিত করুন বাটনে ট্যাপ করুন।')}</i>"
    )
    markup = InlineKeyboardMarkup()
    markup.row(pbtn(
        L(lang, f"✅ Confirm Exchange ({name})", f"✅ নিশ্চিত করুন ({name})"),
        callback_data=f"exec_buy_{pack_id}",
        style="success"
    ))
    add_footer_buttons(markup, lang=lang, back_callback="coins_buy_menu", back_label=L(lang, "⬅️ Back to Store", "⬅️ স্টোরে ফিরে যান"))
    render_view(chat_id, text, reply_markup=markup, message_id=message_id)

@bot.message_handler(commands=["autoclaim", "auto_claim"])
def cmd_autoclaim(message):
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id
    user = get_user(user_id)
    if not _ensure_logged_in_and_subscribed(message.chat.id, user_id, user):
        return
    show_autoclaim_view(message.chat.id, user)

@bot.message_handler(commands=["claim150k", "milestone"])
def cmd_claim150k(message):
    if not ensure_private_message(message):
        return
    cmd_claim(message)

@bot.message_handler(commands=["coins"])
def cmd_coins(message):
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id
    user = get_user(user_id)
    if not _ensure_logged_in_and_subscribed(message.chat.id, user_id, user):
        return
    show_coins_menu_view(message.chat.id, user, reply_to_message_id=message.message_id)

@bot.message_handler(commands=["buy", "mb", "store"])
def cmd_buy(message):
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id
    user = get_user(user_id)
    if not _ensure_logged_in_and_subscribed(message.chat.id, user_id, user):
        return
    show_coin_store_view(message.chat.id, user, reply_to_message_id=message.message_id)

def format_claim_result(user, logs, total_gained, current_coins, streak_days, total_claimed, before_coins=None, extra_banner="", tg_user=None):
    lang = get_user_lang(user)
    if before_coins is None:
        before_coins = max(0, current_coins - total_gained)

    claim_times = (user or {}).get("claim_times") or "00:02"
    t1 = claim_times.split(",")[0].strip() or "00:02"
    sched_str = format_schedule_compact(t1, lang)
    auto_on = (user or {}).get("auto_claim", 1) != 0

    clean_logs = [str(x).strip() for x in (logs or []) if str(x).strip()]
    details_block = ""
    if clean_logs:
        shown_logs = "\n".join(clean_logs[:6])
        details_block = f"\n\n📋 <b>{L(lang, 'Details', 'বিস্তারিত')}:</b>\n{shown_logs}"

    if total_gained > 0:
        base = build_claim_summary_message(user, "Manual", total_gained, current_coins, streak_days, tg_user=tg_user)
        return f"{base}\n{extra_banner.lstrip()}" if extra_banner else base

    last_auto_str = str((user or {}).get("last_auto_claim") or "")
    today_iso = datetime.now(BST).strftime("%Y-%m-%d")
    today_formatted = datetime.now(BST).strftime("%d %b %Y")
    bot_collected = (today_iso in last_auto_str) or (today_formatted in last_auto_str)

    if bot_collected:
        note_text = L(
            lang,
            f"ℹ️ <b>Today's rewards were already auto-collected by the bot.</b>\n📌 <i>Next scheduled run: {sched_str}.</i>",
            f"ℹ️ <b>আজকের রিওয়ার্ড বট ইতিমধ্যে স্বয়ংক্রিয়ভাবে কালেক্ট করেছে।</b>\n📌 <i>পরবর্তী অটো-ক্লেইম: {sched_str}।</i>"
        )
    elif auto_on:
        note_text = L(
            lang,
            f"ℹ️ <b>Today's rewards have already been claimed.</b>\n📌 <i>Your next auto-claim is scheduled for {sched_str}.</i>",
            f"ℹ️ <b>আজকের সব রিওয়ার্ড ইতিমধ্যে সংগৃহীত হয়েছে।</b>\n📌 <i>পরবর্তী রিওয়ার্ডের জন্য {sched_str} পর্যন্ত অপেক্ষা করুন।</i>"
        )
    else:
        note_text = L(
            lang,
            "ℹ️ <b>Today's rewards have already been claimed.</b>\n⏸️ <i>Auto-Claim is currently paused.</i>",
            "ℹ️ <b>আজকের সব রিওয়ার্ড ইতিমধ্যে সংগৃহীত হয়েছে।</b>\n⏸️ <i>অটো-ক্লেইম বর্তমানে বন্ধ আছে।</i>"
        )

    return (
        f"✅ <b>{L(lang, 'Already Claimed Today', 'আজকের রিওয়ার্ড ইতিমধ্যে নেওয়া হয়েছে')}</b>\n\n"
        "<blockquote>"
        f"💰 <b>{L(lang, 'Total Balance', 'মোট ব্যালেন্স')}:</b> <code>{current_coins:,} Coins</code>\n"
        f"🔥 <b>{L(lang, 'Daily Streak', 'ডেইলি স্ট্রিক')}:</b> <b>{streak_days} {L(lang, 'Days', 'দিন')}</b>"
        f"{details_block}{extra_banner}\n\n"
        f"{note_text}"
        "</blockquote>"
    )

def _build_claim_error_view(lang, err_reasons=None, retry_cb="claim_daily_coins"):
    reason_line = ""
    if err_reasons:
        first_err = esc(str(err_reasons[0])[:120])
        reason_line = f"\n📌 <b>{L(lang, 'Details', 'কারণ')}:</b> <code>{first_err}</code>"
    text = build_header("⚠️ <b>TEMPORARY CLAIM ERROR</b>", "⚠️ <b>সাময়িক ক্লেইম সমস্যা</b>", lang) + (
        "<blockquote>"
        f"{L(lang, 'Could not verify or collect rewards from Ryze/Gamize right now due to a temporary server issue.', 'সাময়িক সার্ভার সমস্যার কারণে এই মুহূর্তে Ryze/Gamize থেকে রিওয়ার্ড চেক বা কালেক্ট করা যায়নি।')}"
        f"{reason_line}\n\n"
        f"<i>{L(lang, 'Your streak and coins are safe. Please try again in 1-2 minutes.', 'আপনার স্ট্রিক ও কয়েন সুরক্ষিত আছে। অনুগ্রহ করে ১-২ মিনিট পর আবার চেষ্টা করুন।')}</i>"
        "</blockquote>"
    )
    markup = InlineKeyboardMarkup()
    markup.row(pbtn(L(lang, "🔄 Try Again", "🔄 আবার চেষ্টা করুন"), callback_data=retry_cb, style="success"))
    add_footer_buttons(markup, lang=lang)
    return text, markup

@bot.message_handler(commands=["claim", "checkin"])
def cmd_claim(message):
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id
    user = get_user(user_id)
    lang = get_user_lang(user)
    if not _ensure_logged_in_and_subscribed(message.chat.id, user_id, user):
        return
    if not acquire_user_op("claim", user_id):
        ui_send(message.chat.id, L(
            lang,
            "⏳ <b>Your previous claim request is still processing...</b>",
            "⏳ <b>আপনার আগের ক্লেইম অনুরোধটি এখনো প্রসেস হচ্ছে...</b>"
        ))
        return
    try:
        check_l = _as_dict(api_get_loyalty_profile(user))
        if is_auth_error(check_l):
            send_session_expired(message.chat.id, user_id=user_id, user=user)
            return
        before_coins = _as_int(_as_dict(check_l.get("data")).get("available_point"), _as_int(user.get("current_coins"), 0)) if check_l.get("status") == "success" else _as_int(user.get("current_coins"), 0)
        status_msg_id = render_view(
            message.chat.id,
            L(
                lang,
                "⏳ <b>Checking daily check-in, streak & spin rewards...</b>\n<i>Please wait a few seconds...</i>",
                "⏳ <b>ডেইলি চেক-ইন, স্ট্রিক ও স্পিন রিওয়ার্ড চেক করা হচ্ছে...</b>\n<i>অনুগ্রহ করে কয়েক সেকেন্ড অপেক্ষা করুন...</i>"
            )
        )
        _THREAD_LOCAL.last_claim_meta = None
        logs, total_gained, current_coins = process_full_coin_claim(user)
        claim_meta = getattr(_THREAD_LOCAL, "last_claim_meta", None) or {}
        if claim_meta.get("had_error") and total_gained == 0:
            err_txt, err_mk = _build_claim_error_view(lang, claim_meta.get("error_reasons"), retry_cb="claim_daily_coins")
            render_view(message.chat.id, err_txt, reply_markup=err_mk, message_id=status_msg_id)
            return

        streak_days, total_claimed = update_sim_streak(user_id, user.get("msisdn"), total_gained)
        new_tier, milestone_banner = _check_and_format_milestone_unlock(user, current_coins, lang=lang)
        save_sim_account(user_id, user.get("msisdn"), current_coins=current_coins, last_alert_tier=new_tier)
        user = get_user(user_id)

        markup = InlineKeyboardMarkup()
        markup.row(
            pbtn(L(lang, "🛒 Coin Store", "🛒 কয়েন স্টোর"), callback_data="coins_buy_menu", style="primary")
        )
        add_footer_buttons(markup, lang=lang)
        reply = format_claim_result(
            user, logs, total_gained, current_coins, streak_days, total_claimed,
            before_coins=before_coins, extra_banner=milestone_banner, tg_user=message.from_user
        )
        render_view(message.chat.id, reply, reply_markup=markup, message_id=status_msg_id)
        if total_gained > 0:
            notify_admin_claim(user, "Slash Command /claim", total_gained, current_coins, streak_days, message.from_user)
    finally:
        release_user_op("claim", user_id)

@bot.message_handler(commands=["balance", "bal", "data", "internet", "net", "minute", "min", "mb", "me"])
def cmd_balance(message):
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id
    user = get_user(user_id)
    if not _ensure_logged_in_and_subscribed(message.chat.id, user_id, user):
        return
    show_coin_balance_view(message.chat.id, user)

def build_main_menu_text(user):
    lang = get_user_lang(user)
    if user and user.get("access_token") and user.get("msisdn"):
        coins = user.get("current_coins") or 0
        auto_claim_enabled = user.get("auto_claim", 1) != 0
        auto_status = (
            f"🟢 <b>{L(lang, 'Active', 'চালু')}</b>"
            if auto_claim_enabled
            else f"⏸️ <b>{L(lang, 'Paused', 'বন্ধ')}</b>"
        )
        title = L(lang, "🤖 <b>RYZE AUTOMATION HUB</b>", "🤖 <b>RYZE অটোমেশন হাব</b>")
        uid_val = user["user_id"]
        if int(uid_val) == ADMIN_ID:
            plan_txt = f"🟢 <b>{L(lang, 'Admin', 'অ্যাডমিন')}</b>"
        elif _as_int(user.get("admin_approved"), 0) == 1:
            plan_txt = f"🟢 <b>{L(lang, 'Approved', 'অনুমোদিত')}</b>"
        elif is_subscription_active(user):
            d_left = _sub_remaining_days(user.get("sub_expires_at"))
            plan_txt = f"🟢 <b>{L(lang, f'{d_left}d Active', f'{to_bn_digits(d_left)} দিন বাকি')}</b>"
        else:
            plan_txt = f"🔴 <b>{L(lang, 'Expired', 'মেয়াদ শেষ')}</b>"

        return (
            f"{title}\n{HUB_DIVIDER}\n\n"
            f"🆔 <b>{L(lang, 'User ID', 'ইউজার আইডি')}:</b> <b><code>{uid_val}</code></b>\n\n"
            f"📱 <b>{L(lang, 'Number', 'নম্বর')}:</b> <b><code>{esc(user['msisdn'])}</code></b>\n\n"
            f"🪙 <b>{L(lang, 'Coins', 'কয়েন')}:</b> <b><code>{coins:,}</code></b>\n\n"
            f"⏰ <b>{L(lang, 'Auto-Claim', 'অটো-ক্লেইম')}:</b> {auto_status}\n\n"
            f"📅 <b>{L(lang, 'Plan', 'প্ল্যান')}:</b> {plan_txt}\n\n"
            f"✨ <b>{L(lang, 'Choose an option below:', 'নিচের মেনু থেকে একটি অপশন বেছে নিন:')}</b>"
        )

    if is_subscription_active(user):
        is_admin = bool(user and int(user.get("user_id") or 0) == ADMIN_ID)
        is_admin_approved = bool(user and _as_int(user.get("admin_approved"), 0) == 1)
        plan_note = (
            L(lang, "Admin Unlimited Access", "অ্যাডমিন আনলিমিটেড অ্যাক্সেস")
            if is_admin
            else (
                L(lang, "Admin Approved (No Referrals Needed)", "অ্যাডমিন অনুমোদিত (রেফার ছাড়াই লগইন সক্রিয়)")
                if is_admin_approved
                else L(
                    lang,
                    f"{SUBSCRIPTION_DAYS}-Day Pass Active ({_sub_remaining_days((user or {}).get('sub_expires_at'))}d left)",
                    f"{to_bn_digits(SUBSCRIPTION_DAYS)}-দিনের প্ল্যান সক্রিয় ({to_bn_digits(_sub_remaining_days((user or {}).get('sub_expires_at')))} দিন বাকি)",
                )
            )
        )
        return build_header("🤖 <b>RYZE AUTOMATION HUB</b>", "🤖 <b>RYZE অটোমেশন হাব</b>", lang) + (
            "<blockquote>"
            f"🔓 <b>{L(lang, 'Status', 'স্ট্যাটাস')}:</b> {L(lang, 'Unlocked & Ready to Login', 'লগইনের জন্য প্রস্তুত')}\n"
            f"📅 <b>{L(lang, 'Plan', 'প্ল্যান')}:</b> <code>{esc(plan_note)}</code>\n\n"
            f"{L(lang, 'Log in with 1 Ryze number to enable daily automatic coin claims (up to 165K+ Coins with spins & 7-day milestones) and the free MB store.', 'দৈনিক অটোমেটিক কয়েন ক্লেইম (স্পিন ও ৭-দিনের মাইলস্টোনসহ সর্বোচ্চ ১৬৫K+ কয়েন) এবং ফ্রি এমবি স্টোর ব্যবহার করতে আপনার ১টি Ryze নম্বর দিয়ে লগইন করুন।')}"
            "</blockquote>\n\n"
            f"👉 {L(lang, 'Tap <b>Login Ryze Account</b> below to get started.', 'শুরু করতে নিচের <b>Ryze অ্যাকাউন্ট লগইন</b> বাটনে ট্যাপ করুন।')}"
        )

    uid = (user or {}).get("user_id") or 0
    total, cycle, rem, _exp = get_referral_progress(user)
    ref_link, _share_url = _build_referral_links(uid)
    return build_header("🤖 <b>RYZE AUTOMATION HUB</b>", "🤖 <b>RYZE অটোমেশন হাব</b>", lang) + (
        "<blockquote>"
        f"🔒 <b>{L(lang, 'Status', 'স্ট্যাটাস')}:</b> {L(lang, '5 Referrals Required to Login', 'লগইন করতে ৫টি রেফার প্রয়োজন')}\n"
        f"👥 <b>{L(lang, 'Progress', 'অগ্রগতি')}:</b> <code>{cycle}/{REQUIRED_REFERRALS}</code> "
        f"<i>({L(lang, f'{rem} more needed', f'আরও {to_bn_digits(rem)}টি বাকি')})</i>\n"
        f"📊 <b>{L(lang, 'Total Referrals', 'মোট রেফার')}:</b> <code>{total}</code>\n\n"
        f"📌 <b>{L(lang, 'Your Referral Link', 'আপনার রেফারেল লিংক')}:</b>\n"
        f"<code>{esc(ref_link)}</code>"
        "</blockquote>\n\n"
        f"💡 <i>{L(lang, f'Invite {REQUIRED_REFERRALS} friends who join all {len(REQUIRED_CHANNELS)} channels to unlock Login + {SUBSCRIPTION_DAYS} Days (3 Months) of Auto-Claim.', f'{to_bn_digits(REQUIRED_REFERRALS)} জন বন্ধুকে আপনার লিংক থেকে {to_bn_digits(len(REQUIRED_CHANNELS))}টি চ্যানেলেই জয়েন করালেই লগইন ও {to_bn_digits(SUBSCRIPTION_DAYS)} দিনের (৩ মাস) অটো-ক্লেইম চালু হবে।')}</i>"
    )

@bot.message_handler(commands=["start", "menu"])
def cmd_start(message):
    if getattr(message.chat, "type", None) == "private" and getattr(message, "from_user", None):
        _capture_pending_referral(message.from_user.id, getattr(message, "text", ""), message.from_user)
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id

    save_user(
        user_id,
        _sync_sim=False,
        state=None,
        otp_token=None,
        first_name=message.from_user.first_name,
        username=message.from_user.username
    )
    user = get_user(user_id)
    text = build_main_menu_text(user)
    safe_telegram_call(
        bot.send_message,
        message.chat.id,
        text,
        reply_markup=build_main_menu(user),
        reply_to_message_id=message.message_id,
        user_id=user_id,
        raise_on_other=False,
    )

@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    if not ensure_private_callback(call):
        return
    user_id = call.from_user.id
    user = get_user(user_id)
    lang = get_user_lang(user)
    data = call.data

    def _safe_answer(msg_txt="", show_alert=False):
        try:
            ui_answer(call.id, msg_txt, show_alert=show_alert)
        except Exception:
            pass

    def _require_logged_in():
        if not user or not user.get("access_token"):
            _safe_answer(L(lang, "Please log in first!", "দয়া করে আগে লগইন করুন!"), show_alert=True)
            send_login_required(call.message.chat.id, call.message.message_id, user_id=user_id, user=user)
            return False
        if not is_subscription_active(user):
            _safe_answer(L(lang, f"{SUBSCRIPTION_DAYS}-day plan expired!", f"{to_bn_digits(SUBSCRIPTION_DAYS)} দিনের মেয়াদ শেষ!"), show_alert=True)
            handle_user_logout(user_id)
            fresh = get_user(user_id)
            show_referral_view(call.message.chat.id, fresh, message_id=call.message.message_id, expired_notice=True)
            return False
        return True

    if data == "close_message":
        _safe_answer(L(lang, "Closed", "বন্ধ করা হয়েছে"))
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        return

    elif data == "verify_force_sub":
        joined, statuses, api_err = check_user_channel_membership(user_id, use_cache=False)
        if not joined:
            if api_err:
                _safe_answer(
                    L(lang, "⚠️ Verification failed temporarily. Please try again!", "⚠️ সাময়িকভাবে যাচাই করা যায়নি, একটু পর আবার চেষ্টা করুন!"),
                    show_alert=True,
                )
            else:
                missing_names = ", ".join(s["title"] for s in statuses if not s.get("joined"))
                _safe_answer(
                    L(
                        lang,
                        f"❌ Still not joined: {missing_names}",
                        f"❌ এখনো জয়েন করেননি: {missing_names}",
                    ),
                    show_alert=True,
                )
            prompt_text, prompt_markup = build_force_sub_prompt(user_id, lang=lang, statuses=statuses, api_error=api_err)
            render_view(call.message.chat.id, prompt_text, reply_markup=prompt_markup, message_id=call.message.message_id)
            return
        _safe_answer(L(lang, "✅ Verified! Welcome!", "✅ ভেরিফাই সফল! স্বাগতম!"))
        if int(user_id) != ADMIN_ID:
            finalize_pending_referral_if_verified(user_id, tg_user=call.from_user)
        save_user(
            user_id,
            _sync_sim=False,
            state=None,
            otp_token=None,
            first_name=call.from_user.first_name,
            username=call.from_user.username,
        )
        user = get_user(user_id)
        render_view(
            call.message.chat.id,
            build_main_menu_text(user),
            reply_markup=build_main_menu(user),
            message_id=call.message.message_id,
        )
        return

    elif data == "stop_notifications":
        save_user(user_id, notifications_muted=1)
        _safe_answer(L(lang, "🔕 Login reminders muted", "🔕 লগইন রিমাইন্ডার বন্ধ করা হয়েছে"))
        text = build_header("🔕 <b>LOGIN REMINDERS MUTED</b>", "🔕 <b>লগইন রিমাইন্ডার বন্ধ করা হয়েছে!</b>", lang) + (
            "<blockquote>"
            f"{L(lang, 'Logged-out midnight reminder alerts have been turned off. You will no longer receive daily login reminder messages while logged out.', 'আপনার জন্য মধ্যরাতের লগআউট রিমাইন্ডার বন্ধ করা হয়েছে। লগআউট থাকা অবস্থায় আর অটো-রিমাইন্ডার মেসেজ যাবে না।')}"
            "</blockquote>\n\n"
            f"💡 <i>{L(lang, 'You can tap Login Account anytime or use /start when you want to resume daily coin claims.', 'যেকোনো সময় /start দিয়ে বা নিচের বাটনে ট্যাপ করে আবার লগইন ও অটো-ক্লেইম চালু করতে পারবেন।')}</i>"
        )
        markup = InlineKeyboardMarkup()
        markup.row(pbtn(L(lang, "🔑 Login Account", "🔑 লগইন করুন"), callback_data="start_login", style="success"))
        markup.row(pbtn(L(lang, "🔔 Re-enable Reminders", "🔔 রিমাইন্ডার চালু করুন"), callback_data="enable_notifications", style="primary"))
        add_footer_buttons(markup, lang=lang)
        render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)
        return

    elif data == "enable_notifications":
        save_user(user_id, notifications_muted=0)
        _safe_answer(L(lang, "🔔 Login reminders enabled", "🔔 রিমাইন্ডার চালু করা হয়েছে"))
        text = build_header("🔔 <b>LOGIN REMINDERS ENABLED</b>", "🔔 <b>রিমাইন্ডার পুনরায় চালু হয়েছে!</b>", lang) + (
            "<blockquote>"
            f"{L(lang, 'Daily login reminder alerts have been re-enabled.', 'আপনার জন্য লগইন রিমাইন্ডার পুনরায় সক্রিয় করা হয়েছে।')}"
            "</blockquote>\n\n"
            f"💡 <i>{L(lang, 'Tap Login Account below to connect your Ryze number and start automatic daily coin collection.', 'প্রতিদিন স্বয়ংক্রিয়ভাবে কয়েন পেতে নিচের বাটনে ট্যাপ করে আপনার RYZE অ্যাকাউন্ট লগইন করুন।')}</i>"
        )
        markup = InlineKeyboardMarkup()
        markup.row(pbtn(L(lang, "🔑 Login Account", "🔑 লগইন করুন"), callback_data="start_login", style="success"))
        markup.row(pbtn(L(lang, "🔕 Mute Reminders", "🔕 রিমাইন্ডার বন্ধ করুন"), callback_data="stop_notifications", style="danger"))
        add_footer_buttons(markup, lang=lang)
        render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)
        return

    elif data == "main_menu":
        _safe_answer()
        if user and (user.get("state") is not None or user.get("otp_token") is not None):
            save_user(user_id, _sync_sim=False, state=None, otp_token=None)
            user = get_user(user_id)
        if not is_subscription_active(user):
            verify_pending_referrals(ref_id=user_id)
            user = get_user(user_id)
        text = build_main_menu_text(user)
        render_view(call.message.chat.id, text, reply_markup=build_main_menu(user), message_id=call.message.message_id)

    elif data == "refer_menu":
        _safe_answer()
        verify_pending_referrals(ref_id=user_id)
        user = get_user(user_id)
        if not user:
            save_user(
                user_id,
                _sync_sim=False,
                first_name=call.from_user.first_name,
                username=call.from_user.username,
            )
            user = get_user(user_id)
        show_referral_view(call.message.chat.id, user, message_id=call.message.message_id)

    elif data == "start_login":
        ok, user = _ensure_login_flow_eligible(
            call.message.chat.id,
            user_id,
            user,
            message_id=call.message.message_id,
            call_id=call.id,
        )
        if not ok:
            return
        _safe_answer()
        show_login_prompt(call.message.chat.id, user or {"user_id": user_id, "language": lang}, call.message.message_id)

    elif data == "resend_otp":
        ok, user = _ensure_login_flow_eligible(
            call.message.chat.id,
            user_id,
            user,
            message_id=call.message.message_id,
            call_id=call.id,
        )
        if not ok:
            return
        st = str((user or {}).get("state") or "")
        target_msisdn = st.split(":", 1)[1] if st.startswith("WAITING_OTP:") and ":" in st else ""
        if not target_msisdn:
            _safe_answer()
            show_login_prompt(call.message.chat.id, user or {"user_id": user_id, "language": lang}, call.message.message_id)
            return
        _dispatch_otp_send(
            call.message.chat.id, user_id, user, target_msisdn,
            message_id=call.message.message_id, call_id=call.id, lang=lang
        )

    elif data == "coins_menu":
        if not _require_logged_in():
            return
        _safe_answer(L(lang, "Loading coin profile...", "কয়েন প্রোফাইল লোড হচ্ছে..."))
        show_coins_menu_view(call.message.chat.id, user, call.message.message_id)

    elif data == "coins_buy_menu":
        if not _require_logged_in():
            return
        _safe_answer(L(lang, "Loading Coin Store...", "কয়েন স্টোর লোড হচ্ছে..."))
        show_coin_store_view(call.message.chat.id, user, call.message.message_id)

    elif data in ["claim_daily_coins", "claim_milestone_150k"]:
        if not _require_logged_in():
            return
        if not acquire_user_op("claim", user_id):
            _safe_answer(L(lang, "⏳ Previous claim is still running, please wait...", "⏳ আগের ক্লেইম এখনো চলছে, একটু অপেক্ষা করুন..."), show_alert=True)
            return
        try:
            _safe_answer(L(lang, "⏳ Checking rewards & streak...", "⏳ রিওয়ার্ড ও স্ট্রিক চেক হচ্ছে..."))
            check_res = _as_dict(api_get_loyalty_profile(user))
            if is_auth_error(check_res):
                send_session_expired(call.message.chat.id, call.message.message_id, user_id=user_id, user=user)
                return
            before_coins = _as_int(_as_dict(check_res.get("data")).get("available_point"), _as_int(user.get("current_coins"), 0)) if check_res.get("status") == "success" else _as_int(user.get("current_coins"), 0)

            status_msg_id = render_view(
                call.message.chat.id,
                L(
                    lang,
                    "⏳ <b>Checking daily check-in, streak & spin rewards...</b>\n<i>Please wait a few seconds...</i>",
                    "⏳ <b>ডেইলি চেক-ইন, স্ট্রিক ও স্পিন রিওয়ার্ড চেক করা হচ্ছে...</b>\n<i>অনুগ্রহ করে কয়েক সেকেন্ড অপেক্ষা করুন...</i>"
                ),
                message_id=call.message.message_id
            )

            _THREAD_LOCAL.last_claim_meta = None
            logs, total_gained, current_coins = process_full_coin_claim(user)
            claim_meta = getattr(_THREAD_LOCAL, "last_claim_meta", None) or {}
            if claim_meta.get("had_error") and total_gained == 0:
                err_txt, err_mk = _build_claim_error_view(lang, claim_meta.get("error_reasons"), retry_cb="claim_daily_coins")
                render_view(call.message.chat.id, err_txt, reply_markup=err_mk, message_id=status_msg_id)
                return

            streak_days, total_claimed = update_sim_streak(user_id, user.get("msisdn"), total_gained)
            new_tier, milestone_banner = _check_and_format_milestone_unlock(user, current_coins, lang=lang)
            save_sim_account(user_id, user.get("msisdn"), current_coins=current_coins, last_alert_tier=new_tier)
            user = get_user(user_id)

            markup = InlineKeyboardMarkup()
            markup.row(
                pbtn(L(lang, "🛒 Coin Store", "🛒 কয়েন স্টোর"), callback_data="coins_buy_menu", style="primary")
            )
            add_footer_buttons(markup, lang=lang)

            reply = format_claim_result(
                user, logs, total_gained, current_coins, streak_days, total_claimed,
                before_coins=before_coins, extra_banner=milestone_banner, tg_user=call.from_user
            )
            render_view(call.message.chat.id, reply, reply_markup=markup, message_id=status_msg_id)

            # NOTIFY ADMIN OF MANUAL CLAIM ONLY IF COINS GAINED
            if total_gained > 0:
                notify_admin_claim(user, "Manual Button Claim", total_gained, current_coins, streak_days, call.from_user)
        finally:
            release_user_op("claim", user_id)

    elif data.startswith("buy_coin_"):
        if not _require_logged_in():
            return
        pack_id = data.replace("buy_coin_", "")
        show_buy_confirm_view(call.message.chat.id, user, pack_id, call_id=call.id, message_id=call.message.message_id)

    elif data.startswith("exec_buy_"):
        if not _require_logged_in():
            return
        pack_id = data.replace("exec_buy_", "")
        pack_map = get_coin_pack_map()
        if pack_id not in pack_map:
            _safe_answer(L(lang, "Unknown pack!", "অজানা প্যাকেজ!"), show_alert=True)
            return
        if not acquire_user_op("buy", user_id):
            _safe_answer(L(lang, "⏳ Purchase already in progress, please wait!", "⏳ ক্রয় প্রক্রিয়া এখনো চলছে, অপেক্ষা করুন!"), show_alert=True)
            return
        try:
            _pid, p_code, price_raw, name, val_en, val_bn = pack_map[pack_id]
            val_txt = val_bn if lang == "bn" else val_en
            _safe_answer(L(lang, f"Exchanging for {name}...", f"{name} নেওয়া হচ্ছে..."))

            status_msg_id = render_view(
                call.message.chat.id,
                L(
                    lang,
                    f"⏳ <b>Processing {esc(name)} exchange...</b>\n<i>Please wait...</i>",
                    f"⏳ <b>{esc(name)} এক্সচেঞ্জ প্রসেস হচ্ছে...</b>\n<i>অনুগ্রহ করে অপেক্ষা করুন...</i>"
                ),
                message_id=call.message.message_id
            )

            res = api_buy_with_coin(user, pack_id, p_code, price_raw)
            if is_auth_error(res):
                send_session_expired(call.message.chat.id, status_msg_id, user_id=user_id, user=user)
                return

            # Refresh local coin balance after attempt & recalibrate alert threshold if purchased
            try:
                l_after = _as_dict(api_get_loyalty_profile(user))
                l_after_data = _as_dict(l_after.get("data"))
                if l_after.get("status") == "success" and l_after_data:
                    after_coins = _as_int(l_after_data.get("available_point"), _as_int(user.get("current_coins"), 0))
                    update_fields = {"current_coins": after_coins}
                    if res.get("status") == "success":
                        affordable_after = [int(p[2]) for p in get_coin_packs() if int(p[2]) <= after_coins]
                        update_fields["last_alert_tier"] = max(affordable_after) if affordable_after else 0
                    save_sim_account(user_id, user.get("msisdn"), **update_fields)
            except Exception:
                pass

            msg = esc(res.get("message", L(lang, "No response received.", "সার্ভার থেকে কোনো উত্তর পাওয়া যায়নি।")))
            markup = InlineKeyboardMarkup()
            markup.row(
                pbtn(L(lang, "🛒 Coin Store", "🛒 স্টোর"), callback_data="coins_buy_menu", style="primary"),
                pbtn(L(lang, "📊 Balance", "📊 ব্যালেন্স"), callback_data="my_balance", style="primary")
            )
            add_footer_buttons(markup, lang=lang)

            if res.get("status") == "success":
                notify_admin_exchange(user, name, int(price_raw), val_en, call.from_user)
                reply = build_header("🎉 <b>PACK PURCHASE SUCCESSFUL!</b>", "🎉 <b>প্যাক সফলভাবে কেনা হয়েছে!</b>", lang) + (
                    "<blockquote>"
                    f"📦 <b>{L(lang, 'Package', 'প্যাকেজ')}:</b> <code>{esc(name)} ({esc(val_txt)})</code>\n"
                    f"💸 <b>{L(lang, 'Spent', 'খরচ')}:</b> <code>{int(price_raw):,} Coins</code>\n"
                    f"📝 <b>{L(lang, 'Details', 'বিস্তারিত')}:</b> {msg}"
                    "</blockquote>\n\n"
                    f"✅ {L(lang, 'Data has been added to your Ryze SIM.', 'আপনার Ryze সিমে ডাটা যোগ করা হয়েছে।')}"
                )
            else:
                reply = build_header("⚠️ <b>PACK PURCHASE FAILED</b>", "⚠️ <b>প্যাক কেনা ব্যর্থ হয়েছে</b>", lang) + (
                    "<blockquote>"
                    f"📦 <b>{L(lang, 'Package', 'প্যাকেজ')}:</b> <code>{esc(name)} ({esc(val_txt)})</code>\n"
                    f"📌 <b>{L(lang, 'Reason', 'কারণ')}:</b> {msg}"
                    "</blockquote>\n\n"
                    f"<i>{L(lang, 'Tip: Check your available coin balance and try again.', 'টিপস: আপনার পর্যাপ্ত কয়েন ব্যালেন্স আছে কিনা দেখে আবার চেষ্টা করুন।')}</i>"
                )
            render_view(call.message.chat.id, reply, reply_markup=markup, message_id=status_msg_id)
        finally:
            release_user_op("buy", user_id)

    elif data == "my_balance":
        if not _require_logged_in():
            return
        _safe_answer(L(lang, "Fetching balance & data info...", "ব্যালেন্স ও ডাটা তথ্য লোড হচ্ছে..."))
        show_coin_balance_view(call.message.chat.id, user, call.message.message_id)

    elif data == "autoclaim_menu":
        if not _require_logged_in():
            return
        _safe_answer()
        show_autoclaim_view(call.message.chat.id, user, call.message.message_id)

    elif data in ["autoclaim_pick_t1", "autoclaim_pick_t2"]:
        if not _require_logged_in():
            return
        _safe_answer()
        show_autoclaim_picker(call.message.chat.id, user, call.message.message_id)

    elif data.startswith("set_slot_1_") or data.startswith("set_slot_2_"):
        if not _require_logged_in():
            return
        raw_time = data.replace("set_slot_1_", "").replace("set_slot_2_", "").strip()
        m_slot = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", raw_time)
        if not m_slot:
            _safe_answer(L(lang, "⚠️ Invalid time value!", "⚠️ ভুল সময় নির্বাচন করা হয়েছে!"), show_alert=True)
            return
        time_val = f"{int(m_slot.group(1)):02d}:{int(m_slot.group(2)):02d}"
        save_user(user_id, claim_times=time_val, auto_claim=1)
        user = get_user(user_id)
        _safe_answer(
            L(
                lang,
                f"✅ Auto-Claim time set to {format_schedule_compact(time_val, 'en')}!",
                f"✅ অটো-ক্লেইম সময় {format_schedule_compact(time_val, 'bn')} সেট করা হয়েছে!"
            ),
            show_alert=True
        )
        show_autoclaim_view(call.message.chat.id, user, call.message.message_id)

    elif data in ["prompt_custom_time_1", "prompt_custom_time_2"]:
        if not _require_logged_in():
            return
        _safe_answer()
        save_user(user_id, state="WAITING_TIME1")
        markup = InlineKeyboardMarkup()
        add_footer_buttons(markup, lang=lang, include_home=False, include_close=False, back_callback="autoclaim_menu", back_label=L(lang, "❌ Cancel", "❌ বাতিল"))
        text = build_header("✍️ <b>ENTER CUSTOM TIME</b>", "✍️ <b>কাস্টম সময় লিখুন</b>", lang) + (
            "<blockquote>"
            f"{L(lang, 'Send the daily auto-claim time in 24-hour format (<code>HH:MM</code>).', '২৪-ঘণ্টার ফরম্যাটে (<code>HH:MM</code>) আপনার পছন্দের সময় লিখে পাঠান।')}\n\n"
            f"<i>{L(lang, 'Examples: <code>00:02</code> (12:02 AM), <code>08:30</code> (8:30 AM), <code>18:45</code> (6:45 PM)', 'উদাহরণ: <code>00:02</code> (রাত ১২:০২), <code>08:30</code> (সকাল ৮:৩০), <code>18:45</code> (সন্ধ্যা ৬:৪৫)')}</i>"
            "</blockquote>"
        )
        render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)

    elif data == "autoclaim_reset_default":
        if not _require_logged_in():
            return
        save_user(user_id, claim_times="00:02", auto_claim=1)
        user = get_user(user_id)
        _safe_answer(
            L(lang, "🔄 Default time (12:02 AM BST) restored!", "🔄 ডিফল্ট সময় (রাত ১২:০২ BST) রিসেট করা হয়েছে!"),
            show_alert=True
        )
        show_autoclaim_view(call.message.chat.id, user, call.message.message_id)

    elif data in ["autoclaim_enable", "autoclaim_disable"]:
        if not _require_logged_in():
            return
        new_val = 1 if data == "autoclaim_enable" else 0
        save_user(user_id, auto_claim=new_val)
        user = get_user(user_id)
        _safe_answer(
            L(lang, "▶️ Auto-Claim enabled!", "▶️ অটো-ক্লেইম চালু করা হয়েছে!")
            if new_val == 1
            else L(lang, "⏸️ Auto-Claim paused!", "⏸️ অটো-ক্লেইম বন্ধ করা হয়েছে!")
        )
        show_autoclaim_view(call.message.chat.id, user, call.message.message_id)

    elif data == "autoclaim_run_now":
        if not _require_logged_in():
            return
        if not acquire_user_op("claim", user_id):
            _safe_answer(L(lang, "⏳ Claim already in progress, please wait!", "⏳ ক্লেইম ইতিমধ্যে চলছে, একটু অপেক্ষা করুন!"), show_alert=True)
            return
        try:
            _safe_answer(L(lang, "Starting auto-claim...", "অটো-ক্লেইম চালু হচ্ছে..."))
            status_msg_id = render_view(
                call.message.chat.id,
                L(
                    lang,
                    "⏳ <b>Running auto-claim now...</b>\n<i>Checking coins, streaks and spin rewards...</i>",
                    "⏳ <b>এখনই অটো-ক্লেইম চালানো হচ্ছে...</b>\n<i>কয়েন, স্ট্রিক ও স্পিন রিওয়ার্ড চেক হচ্ছে...</i>"
                ),
                message_id=call.message.message_id
            )
            ok, err_logs, _gained, _coins = run_auto_claim_for_user(
                user,
                trigger_name=L(lang, "Manual Run", "ম্যানুয়াল রান"),
                message_id=status_msg_id
            )
            if not ok and "session expired" not in "; ".join(str(x) for x in (err_logs or [])).lower():
                err_txt, err_mk = _build_claim_error_view(lang, err_logs, retry_cb="autoclaim_run_now")
                render_view(call.message.chat.id, err_txt, reply_markup=err_mk, message_id=status_msg_id)
        finally:
            release_user_op("claim", user_id)

    elif data in ["logout_prompt", "logout_confirm"]:
        if not _require_logged_in():
            return
        _safe_answer()
        show_logout_prompt(call.message.chat.id, user, call.message.message_id)

    elif data == "logout_confirmed":
        handle_user_logout(user_id)
        user = get_user(user_id)
        lang = get_user_lang(user)
        _safe_answer(L(lang, "Logout successful!", "সফলভাবে লগআউট হয়েছে!"))
        text = build_header("🚪 <b>LOGGED OUT SUCCESSFULLY</b>", "🚪 <b>সফলভাবে লগআউট হয়েছে</b>", lang) + (
            "<blockquote>"
            f"{L(lang, 'Your Ryze account has been logged out from this bot and auto-claim is paused.', 'বট থেকে আপনার Ryze অ্যাকাউন্ট লগআউট করা হয়েছে এবং অটো-ক্লেইম বন্ধ রাখা হয়েছে।')}\n\n"
            f"💰 {L(lang, 'Your coins inside the Ryze app remain safe (local bot streak counters were reset).', 'Ryze অ্যাপে থাকা আপনার কয়েন সুরক্ষিত রয়েছে (বটের লোকাল স্ট্রিক ও হিস্ট্রি রিসেট করা হয়েছে)।')}"
            "</blockquote>\n\n"
            f"👉 {L(lang, 'Tap <b>Login Account</b> below or type /login to reconnect.', 'আবার লগইন করতে নিচের <b>লগইন করুন</b> বাটনে ট্যাপ করুন অথবা /login লিখুন।')}"
        )
        markup = InlineKeyboardMarkup()
        markup.row(pbtn(L(lang, "🔑 Login Account", "🔑 আবার লগইন করুন"), callback_data="start_login", style="success"))
        add_footer_buttons(markup, lang=lang)
        render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)

    elif data == "admin_refresh_report" or data.startswith("admin_page_"):
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "Unauthorized", show_alert=True)
            return
        try:
            pg = int(data.replace("admin_page_", "")) if data.startswith("admin_page_") else 0
        except Exception:
            pg = 0
        ui_answer(call.id, f"Loading page {pg + 1}...")
        text, cur_pg, total_pgs = generate_admin_report_text(page=pg)
        render_view(call.message.chat.id, text, reply_markup=build_admin_report_markup(cur_pg, total_pgs), message_id=call.message.message_id)

    elif data.startswith("admin_uclaim_"):
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "Unauthorized", show_alert=True)
            return
        try:
            target_uid = int(data[len("admin_uclaim_"):])
        except Exception:
            ui_answer(call.id, "Invalid user ID", show_alert=True)
            return
        ui_answer(call.id, f"Running claim for {target_uid}...")
        sims = get_user_sims(target_uid, active_only=True)
        if not sims:
            ui_send(call.message.chat.id, f"⚠️ User <code>{target_uid}</code> has no active SIMs.")
            return
        gained_total = 0
        ok_cnt = 0
        for s in sims:
            ok, _logs, gained, _c = run_auto_claim_for_user(s, trigger_name="Admin Force Claim", notify_admin=False)
            if ok:
                ok_cnt += 1
                gained_total += gained
        ui_send(
            call.message.chat.id,
            f"✅ Forced claim complete for <code>{target_uid}</code>: <b>{ok_cnt}/{len(sims)}</b> SIM(s), <code>+{gained_total:,} Coins</code>."
        )
        show_admin_user_view(call.message.chat.id, str(target_uid), message_id=call.message.message_id)

    elif data.startswith("admin_utoggle_"):
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "Unauthorized", show_alert=True)
            return
        try:
            target_uid = int(data[len("admin_utoggle_"):])
        except Exception:
            ui_answer(call.id, "Invalid user ID", show_alert=True)
            return
        target_u = get_user(target_uid)
        if not target_u:
            ui_answer(call.id, "User not found", show_alert=True)
            return
        new_state = 0 if target_u.get("auto_claim", 1) != 0 else 1
        save_user(target_uid, _sync_sim=False, auto_claim=new_state)
        for s in get_user_sims(target_uid, active_only=False):
            save_sim_account(target_uid, s["msisdn"], _sync_user=False, auto_claim=new_state)
        ui_answer(call.id, "Auto-Claim resumed!" if new_state else "Auto-Claim paused!")
        show_admin_user_view(call.message.chat.id, str(target_uid), message_id=call.message.message_id)

    elif data.startswith("admin_uallow_") or data.startswith("admin_urevoke_"):
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "Unauthorized", show_alert=True)
            return
        approved = data.startswith("admin_uallow_")
        prefix = "admin_uallow_" if approved else "admin_urevoke_"
        try:
            target_uid = int(data[len(prefix):])
        except Exception:
            ui_answer(call.id, "Invalid user ID", show_alert=True)
            return
        set_user_admin_login_permission(target_uid, approved=approved, notify_user=True)
        ui_answer(
            call.id,
            "✅ Login permission granted!" if approved else "🔒 Login permission revoked!",
            show_alert=True,
        )
        show_admin_user_view(call.message.chat.id, str(target_uid), message_id=call.message.message_id)

    elif data == "admin_claim_all_users":
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "Unauthorized", show_alert=True)
            return
        ui_answer(call.id, "Auto-claim batch started!")
        run_admin_batch_claim_async(call.message.chat.id)

    elif data == "admin_export_db":
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "Unauthorized", show_alert=True)
            return
        ui_answer(call.id, "Exporting encrypted database snapshot...")
        send_db_backups_to_chat(call.message.chat.id)

    # ---- Emoji Picker Callbacks (admin only) ----
    elif data.startswith("ep_slots_"):
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "⛔ Admin only", show_alert=True)
            return
        try:
            pg = int(data.split("_")[-1])
        except ValueError:
            pg = 0
        ui_answer(call.id)
        text, markup = build_ep_slot_list(pg)
        render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)

    elif data.startswith("ep_packs_"):
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "⛔ Admin only", show_alert=True)
            return
        parts = data.split("_", 3)
        if len(parts) == 4:
            _, _, slot_key, pg_str = parts
        else:
            ui_answer(call.id, "⚠️ Bad callback", show_alert=True)
            return
        try:
            pg = int(pg_str)
        except ValueError:
            pg = 0
        ui_answer(call.id)
        text, markup = build_ep_pack_list(slot_key, pg)
        render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)

    elif data.startswith("ep_grid_"):
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "⛔ Admin only", show_alert=True)
            return
        parts = data.split("_", 4)
        if len(parts) == 5:
            _, _, slot_key, pidx_str, pg_str = parts
        else:
            ui_answer(call.id, "⚠️ Bad callback", show_alert=True)
            return
        try:
            pidx = int(pidx_str)
            pg = int(pg_str)
        except ValueError:
            pidx, pg = 0, 0
        ui_answer(call.id, "Loading emojis…")
        text, markup = build_ep_emoji_grid(slot_key, pidx, pg)
        render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)

    elif data.startswith("ep_apply_"):
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "⛔ Admin only", show_alert=True)
            return
        rest = data[len("ep_apply_"):]
        m = re.match(r"^(.+?)_(\d{10,20})(?:_(\d+))?$", rest)
        if not m:
            ui_answer(call.id, "⚠️ Could not parse emoji ID", show_alert=True)
            return
        slot_key = m.group(1)
        emoji_id = m.group(2)
        pack_idx = int(m.group(3)) if m.group(3) else None
        slot = _SLOT_DICT.get(slot_key)
        if not slot:
            ui_answer(call.id, "⚠️ Unknown slot", show_alert=True)
            return
        alt = slot["keys"][0]
        if pack_idx is not None and 0 <= pack_idx < len(PACK_CATALOG):
            pack_emojis = fetch_pack_emojis(PACK_CATALOG[pack_idx][0])
            alt = next((ea for eid, ea in pack_emojis if eid == emoji_id), alt)
        else:
            found_alt = next(
                (ea for cached in _pack_cache.values() for eid, ea in cached if eid == emoji_id),
                None,
            )
            if found_alt:
                alt = found_alt
        apply_emoji_override(slot_key, emoji_id, alt)
        ui_answer(call.id, f"✅ Applied to {slot['label']}!", show_alert=False)
        slot_idx = next((i for i, (k, _) in enumerate(EMOJI_SLOTS) if k == slot_key), 0)
        text, markup = build_ep_slot_list(slot_idx // _EP_SLOTS_PER_PAGE)
        render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)

    elif data == "ep_reset_all":
        if call.from_user.id != ADMIN_ID:
            ui_answer(call.id, "⛔ Admin only", show_alert=True)
            return
        for slot_key, (emoji_id, alt) in _DEFAULT_SLOT_VALUES.items():
            _set_slot_map_value(slot_key, emoji_id, alt)
        try:
            os.remove(_get_emoji_config_path())
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning("ep_reset_all remove error: %s", e)
        ui_answer(call.id, "✅ All emoji slots reset to default!", show_alert=True)
        text, markup = build_ep_slot_list(0)
        render_view(call.message.chat.id, text, reply_markup=markup, message_id=call.message.message_id)
    else:
        _safe_answer()

def run_admin_batch_claim_async(notify_chat_id):
    """Runs rate-paced batch claim across all eligible active SIM accounts for admin."""
    ui_send(notify_chat_id, "⚡ <b>Starting paced Auto-Claim batch for all active SIMs...</b>\n<i>You will receive a summary when complete.</i>")
    def _run_batch():
        sims = [
            s for s in get_all_active_sim_accounts()
            if not s.get("bot_blocked") and s.get("auto_claim", 1) != 0
        ]
        batch_res = _execute_claim_batch(
            sims,
            lambda s: run_auto_claim_for_user(s, "Admin Batch Trigger"),
            max_workers=3,
            min_interval_sec=1.6,
            retry_cooldown_sec=25.0,
        )
        ok_count = batch_res["earned"] + batch_res["zero_ok"]
        fail_count = batch_res["failed"]
        total_gained = batch_res["total_coins"]
        end_str = datetime.now(BST).strftime("%I:%M:%S %p")
        _update_metrics(
            last_batch_at=datetime.now(BST).strftime("%I:%M %p, %d %b %Y BST"),
            last_batch_trigger="Admin Batch Trigger",
            last_batch_claimed=ok_count,
            last_batch_failed=fail_count,
        )
        fail_block = ""
        if batch_res["failed_details"]:
            shown = [f"• {esc(x)}" for x in batch_res["failed_details"][:10]]
            fail_block = "\n\n⚠️ <b>Failed Details:</b>\n" + "\n".join(shown)
        send_admin_alert(
            "⚡ <b>Admin Batch Claim Complete</b>\n\n"
            "<blockquote>"
            f"✅ <b>Coins Claimed (&gt;0):</b> <code>{batch_res['earned']}/{len(sims)}</code>\n"
            f"ℹ️ <b>Already Claimed (0):</b> <code>{batch_res['zero_ok']}</code>\n"
            f"⚠️ <b>Failed / Expired:</b> <code>{fail_count}</code>\n"
            f"🪙 <b>Total Coins Collected:</b> <code>+{total_gained:,} Coins</code>\n"
            f"🕒 <b>Completed At:</b> <code>{end_str} BST</code>"
            "</blockquote>"
            f"{fail_block}"
        )
    threading.Thread(target=_run_batch, daemon=True).start()

def _find_admin_user_by_query(query_str):
    q = str(query_str or "").strip()
    if not q:
        return None
    if q.isdigit() and len(q) <= 15 and not (q.startswith("01") and len(q) == 11) and not (q.startswith("8801") and len(q) == 13):
        u = get_user(int(q))
        if u:
            return u
    clean_digits = "".join(filter(str.isdigit, q))
    candidates = {q}
    if clean_digits:
        candidates.add(clean_digits)
        if clean_digits.startswith("8801") and len(clean_digits) == 13:
            candidates.add("0" + clean_digits[3:])
        elif clean_digits.startswith("01") and len(clean_digits) == 11:
            candidates.add("88" + clean_digits)
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        uname_clean = q.lstrip("@").strip()
        if uname_clean:
            c.execute("SELECT user_id FROM users WHERE LOWER(username) = LOWER(?)", (uname_clean,))
            r_un = c.fetchone()
            if r_un:
                return get_user(r_un[0])
        for cand in candidates:
            c.execute("SELECT user_id FROM users WHERE msisdn = ?", (cand,))
            r = c.fetchone()
            if r:
                return get_user(r[0])
            c.execute("SELECT user_id FROM sim_accounts WHERE msisdn = ?", (cand,))
            r2 = c.fetchone()
            if r2:
                return get_user(r2[0])
    return None

def set_user_admin_login_permission(target_uid, approved=True, notify_user=True):
    """Grants or revokes referral-free login access for target_uid."""
    uid = int(target_uid)
    flag = 1 if approved else 0
    save_user(uid, _sync_sim=False, admin_approved=flag)
    u = get_user(uid)
    lang = get_user_lang(u)
    if not flag and uid != ADMIN_ID:
        if u and u.get("access_token") and not is_subscription_active(u):
            handle_user_logout(uid)
            u = get_user(uid)
    if notify_user and uid != ADMIN_ID and not (u and u.get("bot_blocked")):
        if flag:
            is_logged_in = bool(u and u.get("access_token"))
            txt = build_header(
                "🔓 <b>LOGIN ACCESS GRANTED BY ADMIN</b>",
                "🔓 <b>অ্যাডমিন আপনার লগইন অনুমতি দিয়েছেন</b>",
                lang,
            ) + (
                f"<blockquote>"
                f"✅ {L(lang, 'The bot admin approved your account for login without needing referrals!', 'বটের অ্যাডমিন কোনো রেফার ছাড়াই আপনার অ্যাকাউন্টে লগইন করার অনুমতি দিয়েছেন!')}"
                f"</blockquote>\n\n"
                f"👉 {L(lang, 'Tap <b>Login Ryze Account</b> below or send /login to connect your number.', 'আপনার নম্বর যুক্ত করতে নিচের <b>Ryze অ্যাকাউন্ট লগইন</b> বাটনে চাপ দিন অথবা /login লিখুন।')}"
            )
            mk = InlineKeyboardMarkup()
            if not is_logged_in:
                mk.row(pbtn(L(lang, "🔑 Login Ryze Account", "🔑 Ryze অ্যাকাউন্ট লগইন"), callback_data="start_login", style="success"))
            mk.row(pbtn(L(lang, "🏠 Main Menu", "🏠 মূল মেনু"), callback_data="main_menu", style="primary"))
            safe_telegram_call(bot.send_message, uid, txt, reply_markup=mk, user_id=uid, raise_on_other=False)
        else:
            txt = build_header(
                "🔒 <b>ADMIN LOGIN ACCESS REVOKED</b>",
                "🔒 <b>অ্যাডমিন লগইন অনুমতি বাতিল করেছেন</b>",
                lang,
            ) + (
                f"<blockquote>"
                f"⚠️ {L(lang, 'Your referral-free admin login approval has been revoked.', 'রেফার ছাড়াই লগইন করার অ্যাডমিন অনুমতি বাতিল করা হয়েছে।')}"
                f"</blockquote>"
            )
            safe_telegram_call(bot.send_message, uid, txt, user_id=uid, raise_on_other=False)
    return u

def show_admin_user_view(chat_id, query_str, message_id=None):
    target_u = _find_admin_user_by_query(query_str)
    if not target_u:
        render_view(chat_id, f"⚠️ <b>User not found</b> for query: <code>{esc(query_str)}</code>", message_id=message_id)
        return
    uid = target_u["user_id"]
    sims = get_user_sims(uid, active_only=False)
    fname = esc(target_u.get("first_name") or "User")
    uname = f"@{esc(target_u['username'])}" if target_u.get("username") else "No @"
    auto_on = target_u.get("auto_claim", 1) != 0
    is_adm_app = _as_int(target_u.get("admin_approved"), 0) == 1
    status_flags = []
    status_flags.append("🟢 Online" if target_u.get("access_token") else "🔴 Offline")
    if is_adm_app:
        status_flags.append("🔓 Admin Approved")
    if target_u.get("bot_blocked"):
        status_flags.append("🚫 Blocked")
    if target_u.get("notifications_muted"):
        status_flags.append("🔕 Muted")

    sim_lines = []
    for s in sims:
        mark = "✅ Active" if s.get("is_active") else "⚪ Saved"
        tok = "🔑" if s.get("access_token") else "❌"
        sim_lines.append(
            f" • <code>{esc(s['msisdn'])}</code> ({mark}, {tok}, {s.get('current_coins') or 0:,} Coins, {s.get('streak_days') or 0}d)"
        )
    sims_block = "\n".join(sim_lines) if sim_lines else " • <i>No linked SIMs</i>"

    if int(uid) == ADMIN_ID:
        plan_lbl = "Admin"
    elif is_adm_app:
        plan_lbl = "Admin Approved"
    elif is_subscription_active(target_u):
        plan_lbl = f"Active ({_sub_remaining_days(target_u.get('sub_expires_at'))}d)"
    else:
        plan_lbl = "Locked/Expired"

    text = (
        f"🔍 <b>Admin User Inspector</b>\n"
        f"{HUB_DIVIDER}\n\n"
        "<blockquote>"
        f"👤 <b>User:</b> {fname} ({uname}) | <code>{uid}</code>\n"
        f"⚙️ <b>State:</b> {' | '.join(status_flags)}\n"
        f"👥 <b>Referrals:</b> <code>{_as_int(target_u.get('referral_count'), 0)}</code> | "
        f"📅 <b>Plan:</b> <code>{plan_lbl}</code>\n"
        f"⏰ <b>Auto-Claim:</b> {'🟢 Enabled' if auto_on else '⏸️ Paused'} (<code>{esc(target_u.get('claim_times') or '00:02')}</code>)\n"
        f"🪙 <b>Coins:</b> <code>{target_u.get('current_coins') or 0:,}</code> | 🏆 <b>Lifetime:</b> <code>+{target_u.get('total_claimed') or 0:,}</code>\n"
        f"🔥 <b>Streak:</b> <code>{target_u.get('streak_days') or 0} Days</code> | 🕒 <b>Last Auto:</b> <code>{esc(target_u.get('last_auto_claim') or 'Never')}</code>\n\n"
        f"📱 <b>SIM Accounts ({len(sims)}/{MAX_SIMS_PER_USER}):</b>\n{sims_block}"
        "</blockquote>"
    )
    markup = InlineKeyboardMarkup()
    markup.row(
        pbtn("⚡ Force Claim", callback_data=f"admin_uclaim_{uid}", style="success"),
        pbtn("⏸️ Pause Auto" if auto_on else "▶️ Resume Auto", callback_data=f"admin_utoggle_{uid}", style="primary")
    )
    if int(uid) != ADMIN_ID:
        markup.row(
            pbtn("🔒 Revoke Login Access", callback_data=f"admin_urevoke_{uid}", style="danger")
            if is_adm_app
            else pbtn("🔓 Grant Login Access", callback_data=f"admin_uallow_{uid}", style="success")
        )
    markup.row(
        pbtn("📋 Admin Dashboard", callback_data="admin_page_0", style="primary"),
        pbtn("❌ Close", callback_data="close_message", style="danger")
    )
    render_view(chat_id, text, reply_markup=markup, message_id=message_id)

def send_db_backups_to_chat(chat_id):
    """Flushes encrypted JSON backup and sends a WAL-consistent SQLite snapshot."""
    flush_backup_to_disk_now()
    if os.path.exists(BACKUP_FILE):
        with open(BACKUP_FILE, "rb") as f:
            safe_telegram_call(bot.send_document, chat_id, f, caption="users_backup.json (encrypted tokens)", user_id=chat_id)
    if os.path.exists(DB_FILE):
        tmp_db = None
        try:
            tmp_db = create_sqlite_backup_snapshot()
            with open(tmp_db, "rb") as f:
                safe_telegram_call(bot.send_document, chat_id, f, caption="ryze_users.db (encrypted tokens)", user_id=chat_id)
        finally:
            if tmp_db and os.path.exists(tmp_db):
                try:
                    os.remove(tmp_db)
                except Exception:
                    pass

# ================= ADMIN COMMANDS =================
@bot.message_handler(commands=["admin", "report", "users", "stats", "dashboard"])
def cmd_admin_report(message):
    if not ensure_private_message(message):
        return
    if message.from_user.id != ADMIN_ID:
        ui_send(message.chat.id, "⛔ <i>This command is restricted to the bot administrator.</i>")
        return
    text, cur_pg, total_pgs = generate_admin_report_text(page=0)
    ui_send(message.chat.id, text, reply_markup=build_admin_report_markup(cur_pg, total_pgs))

@bot.message_handler(commands=["export", "backup"])
def cmd_admin_export(message):
    if not ensure_private_message(message):
        return
    if message.from_user.id != ADMIN_ID:
        ui_send(message.chat.id, "⛔ <i>This command is restricted to the bot administrator.</i>")
        return
    try:
        raw_cmd = telebot.util.extract_command(message.text or "") or ""
        if raw_cmd == "backup":
            users = get_all_logged_in_users()
            sims = get_all_active_sim_accounts()
            total_users = len(load_backup_users())
            status_text = (
                "📦 <b>Database Backup</b>\n\n"
                "<blockquote>"
                f"👥 <b>Total Users in DB:</b> <code>{total_users}</code>\n"
                f"⚡ <b>Active Logged-in Sessions:</b> <code>{len(users)} Users / {len(sims)} SIMs</code>\n"
                f"📅 <b>Timestamp:</b> <code>{datetime.now(BST).strftime('%Y-%m-%d %I:%M:%S %p')} BST</code>"
                f"</blockquote>"
            )
            ui_send(message.chat.id, status_text)
        send_db_backups_to_chat(message.chat.id)
    except Exception as exc:
        logger.warning("Manual admin export failed: %s", exc)
        ui_send(message.chat.id, f"⚠️ <i>Backup export failed: {esc(exc)}</i>")

def maybe_run_weekly_backup(now_bst=None):
    """Sends encrypted DB + JSON backup to ADMIN_ID once a week on Friday at/after 03:00 BST."""
    now_bst = now_bst or datetime.now(BST)
    if now_bst.weekday() != 4 or now_bst.hour < 3:
        return False
    today_str = now_bst.strftime("%Y-%m-%d")
    stamp_file = os.path.join(DATA_DIR, ".last_auto_backup_date")
    try:
        if os.path.exists(stamp_file):
            with open(stamp_file, "r", encoding="utf-8") as f:
                if f.read().strip() == today_str:
                    return False
    except Exception:
        pass
    try:
        send_db_backups_to_chat(ADMIN_ID)
        with open(stamp_file, "w", encoding="utf-8") as f:
            f.write(today_str)
        logger.info("Scheduled weekly backup sent to admin (%s)", today_str)
        return True
    except Exception as exc:
        logger.warning("Scheduled weekly backup failed: %s", exc)
        return False

def weekly_backup_worker():
    """Background worker that triggers once-weekly encrypted DB backup on Friday ~03:00 BST."""
    time.sleep(45)
    while True:
        try:
            maybe_run_weekly_backup()
        except Exception as exc:
            logger.warning("weekly_backup_worker error: %s", exc)
        time.sleep(1800)

@bot.message_handler(commands=["user", "find", "lookup"])
def cmd_admin_user(message):
    if not ensure_private_message(message):
        return
    if message.from_user.id != ADMIN_ID:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        ui_send(
            message.chat.id,
            "🔍 <b>Usage:</b> <code>/user &lt;telegram_id or 019xxxxxxxx&gt;</code>"
        )
        return
    show_admin_user_view(message.chat.id, parts[1].strip())

@bot.message_handler(commands=["allow", "approve", "permit", "revoke", "unallow"])
def cmd_allow_user(message):
    if not ensure_private_message(message):
        return
    if message.from_user.id != ADMIN_ID:
        ui_send(message.chat.id, "⛔ <i>This command is restricted to the bot administrator.</i>")
        return
    raw_cmd = (telebot.util.extract_command(message.text or "") or "").lower()
    grant = raw_cmd in ("allow", "approve", "permit")
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        ui_send(
            message.chat.id,
            f"🔓 <b>Usage:</b> <code>/{esc(raw_cmd or 'allow')} &lt;telegram_id, @username, or 019xxxxxxxx&gt;</code>"
        )
        return
    query_str = parts[1].strip()
    target_u = _find_admin_user_by_query(query_str)
    if not target_u and query_str.isdigit():
        target_uid = int(query_str)
    elif target_u:
        target_uid = int(target_u["user_id"])
    else:
        ui_send(message.chat.id, f"⚠️ <b>User not found</b> for query: <code>{esc(query_str)}</code>")
        return
    set_user_admin_login_permission(target_uid, approved=grant, notify_user=True)
    status_msg = (
        f"🔓 <b>Login permission granted</b> (no referrals needed) for <code>{target_uid}</code>."
        if grant
        else f"🔒 <b>Login permission revoked</b> for <code>{target_uid}</code>."
    )
    ui_send(message.chat.id, status_msg)
    show_admin_user_view(message.chat.id, str(target_uid))

@bot.message_handler(commands=["claimall"])
def cmd_claimall(message):
    if not ensure_private_message(message):
        return
    if message.from_user.id != ADMIN_ID:
        return
    run_admin_batch_claim_async(message.chat.id)

@bot.message_handler(commands=["emoji", "customemoji", "picker"])
def cmd_emoji_picker(message):
    """Admin-only: open the live emoji customizer."""
    if not ensure_private_message(message):
        return
    if message.from_user.id != ADMIN_ID:
        ui_send(message.chat.id, "⛔ <i>This command is restricted to the bot administrator.</i>")
        return
    text, markup = build_ep_slot_list(0)
    ui_send(message.chat.id, text, reply_markup=markup)

@bot.message_handler(commands=["autostatus", "claimstatus"])
def cmd_autostatus(message):
    if not ensure_private_message(message):
        return
    if message.from_user.id != ADMIN_ID:
        return
    now_str = datetime.now(BST).strftime("%I:%M %p, %d %b %Y BST")
    today_str = datetime.now(BST).strftime("%d %b %Y")
    unauth_today_str = datetime.now(BST).strftime("%Y-%m-%d")
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM users")
        total_reg = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM users WHERE msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != ''")
        total_logged = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM sim_accounts WHERE msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != ''")
        total_sims = c.fetchone()[0]
        c.execute(
            "SELECT COUNT(*) FROM sim_accounts s JOIN users u ON s.user_id = u.user_id "
            "WHERE s.msisdn IS NOT NULL AND s.msisdn != '' AND s.access_token IS NOT NULL AND s.access_token != '' "
            "AND COALESCE(s.auto_claim, 1) != 0 AND COALESCE(u.bot_blocked, 0) = 0"
        )
        auto_active_sims = c.fetchone()[0]
        c.execute(
            "SELECT COUNT(*) FROM sim_accounts WHERE msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != '' AND last_auto_claim LIKE ?",
            (f"%{today_str}%",)
        )
        claimed_today = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM sim_accounts WHERE auto_claim = 0 AND msisdn IS NOT NULL AND msisdn != '' AND access_token IS NOT NULL AND access_token != ''")
        disabled_count = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM users WHERE bot_blocked = 1")
        blocked_users = c.fetchone()[0]
        c.execute(
            "SELECT COUNT(*) FROM users WHERE last_auto_claim LIKE ?",
            (f"%{unauth_today_str}_unauth_remind%",)
        )
        unauth_reminded = c.fetchone()[0]

    text = (
        "<b>RYZE AUTO-CLAIM LIVE STATUS</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "<blockquote>"
        f"📅 <b>Current Time:</b> <code>{now_str}</code>\n"
        f"👥 <b>Total Registered:</b> <code>{total_reg} Users</code>\n"
        f"⚡ <b>Logged-In Active:</b> <code>{total_logged} Users ({total_sims} SIMs)</code>\n"
        f"🟢 <b>Auto-Claim Active:</b> <code>{auto_active_sims} SIMs</code>\n"
        f"⏸️ <b>Auto-Claim Disabled:</b> <code>{disabled_count} SIMs</code>\n"
        f"🚫 <b>Bot-Blocked Users:</b> <code>{blocked_users} Users</code>\n"
        f"✅ <b>Claimed Today ({today_str}):</b> <code>{claimed_today} SIMs</code>\n"
        f"🌙 <b>Unauth Reminders Sent:</b> <code>{unauth_reminded} Users</code>"
        "</blockquote>\n\n"
        "<blockquote>"
        "🛡️ <i>Status: 24/7 VPS Daemon Healthy & Active</i>"
        "</blockquote>"
    )
    markup = InlineKeyboardMarkup()
    markup.row(pbtn("❌ Close", callback_data="close_message", style="danger"))
    ui_send(message.chat.id, text, reply_markup=markup)

def _is_broadcast_command_message(message):
    raw = getattr(message, "text", None) or getattr(message, "caption", None) or ""
    cmd = telebot.util.extract_command(raw)
    return cmd in ("broadcast", "sendall")

@bot.message_handler(func=_is_broadcast_command_message, content_types=["text", "photo", "video", "document"])
def cmd_broadcast(message):
    if not ensure_private_message(message):
        return
    if int(message.from_user.id) != ADMIN_ID:
        ui_send(message.chat.id, "⛔ <b>অনুমতি নেই:</b> এই ব্রডকাস্ট কমান্ডটি শুধুমাত্র বট অ্যাডমিনের জন্য সংরক্ষিত।")
        return

    broadcast_msg = None
    broadcast_text = None
    broadcast_caption_override = None

    if message.reply_to_message:
        broadcast_msg = message.reply_to_message
    elif getattr(message, "photo", None) or getattr(message, "video", None) or getattr(message, "document", None):
        broadcast_msg = message
        raw_cap = getattr(message, "caption", None) or ""
        cap_parts = raw_cap.split(maxsplit=1)
        broadcast_caption_override = cap_parts[1].strip() if len(cap_parts) > 1 else ""
    else:
        raw_text = message.text or getattr(message, "caption", None) or ""
        parts = raw_text.split(maxsplit=1)
        if len(parts) > 1 and parts[1].strip():
            broadcast_text = parts[1].strip()

    if not broadcast_msg and not broadcast_text:
        help_text = (
            "📢 <b>Admin Broadcast Usage Guide:</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<blockquote>"
            "1️⃣ <b>Text Broadcast:</b>\n"
            "<code>/broadcast Your message text here...</code>\n\n"
            "2️⃣ <b>Media / Forwarded Broadcast:</b>\n"
            "Reply to any Photo, Video, Sticker, or Formatted message with <code>/broadcast</code>"
            "</blockquote>"
        )
        ui_send(message.chat.id, help_text)
        return

    # Fetch non-blocked registered users
    with closing(get_db_connection()) as conn:
        c = conn.cursor()
        c.execute("SELECT DISTINCT user_id FROM users WHERE COALESCE(bot_blocked, 0) = 0")
        all_user_ids = [r[0] for r in c.fetchall()]
        c.execute("SELECT COUNT(*) FROM users WHERE bot_blocked = 1")
        skipped_blocked = c.fetchone()[0]

    total_target = len(all_user_ids)
    status_msg = ui_send(
        message.chat.id,
        f"⏳ <b>Broadcast started for {total_target} users</b> <i>(skipped {skipped_blocked} blocked)</i>...\n<i>Please wait while messages are delivered.</i>"
    )
    status_msg_id = getattr(status_msg, "message_id", None)

    def _send_broadcast_text_one(target_id, txt):
        try:
            return safe_telegram_call(
                bot.send_message, target_id, txt,
                user_id=target_id, max_retries=2, raise_on_other=True
            )
        except ApiTelegramException as html_err:
            if "can't parse entities" in str(html_err).lower():
                return safe_telegram_call(
                    bot.send_message, target_id, txt,
                    parse_mode=None, user_id=target_id, max_retries=2, raise_on_other=False
                )
            logger.warning("Broadcast text error (uid=%s): %s", target_id, html_err)
            return None

    def run_broadcast():
        success_count = 0
        blocked_count = 0
        t0 = time.time()

        for target_id in all_user_ids:
            try:
                if broadcast_msg:
                    copy_kwargs = {}
                    if broadcast_caption_override is not None:
                        copy_kwargs["caption"] = apply_premium_emojis(broadcast_caption_override) if broadcast_caption_override else ""
                    try:
                        res = safe_telegram_call(
                            bot.copy_message, target_id, message.chat.id, broadcast_msg.message_id,
                            user_id=target_id, max_retries=2, raise_on_other=True, **copy_kwargs
                        )
                    except ApiTelegramException as cp_err:
                        if broadcast_caption_override is not None and "can't parse entities" in str(cp_err).lower():
                            res = safe_telegram_call(
                                bot.copy_message, target_id, message.chat.id, broadcast_msg.message_id,
                                caption=broadcast_caption_override, parse_mode=None,
                                user_id=target_id, max_retries=2, raise_on_other=False
                            )
                        else:
                            logger.warning("Broadcast copy error (uid=%s): %s", target_id, cp_err)
                            res = None
                else:
                    res = _send_broadcast_text_one(target_id, broadcast_text)
                if res is not None:
                    success_count += 1
                else:
                    blocked_count += 1
            except Exception as b_err:
                logger.warning("Broadcast send error (uid=%s): %s", target_id, b_err)
                blocked_count += 1
            time.sleep(0.05)  # Safe ~20 msgs/sec + 429 retry-after support

        duration = round(time.time() - t0, 1)
        summary = (
            "📢 <b>Broadcast Completed!</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "<blockquote>"
            f"👥 <b>Total Target Users:</b> <code>{total_target}</code>\n"
            f"✅ <b>Successfully Delivered:</b> <code>{success_count}</code>\n"
            f"🚫 <b>Blocked / Failed:</b> <code>{blocked_count}</code> (Skipped pre-blocked: <code>{skipped_blocked}</code>)\n"
            f"⏱️ <b>Time Taken:</b> <code>{duration}s</code>"
            "</blockquote>"
        )
        if status_msg_id:
            try:
                ui_edit(summary, message.chat.id, status_msg_id)
                return
            except Exception:
                pass
        ui_send(message.chat.id, summary)

    threading.Thread(target=run_broadcast, daemon=True).start()

def _build_otp_action_markup(lang="en", include_footer=True):
    """Builds standard Resend OTP / Change Number action keyboard."""
    markup = InlineKeyboardMarkup()
    markup.row(
        pbtn(L(lang, "🔄 Resend OTP", "🔄 আবার OTP পাঠান"), callback_data="resend_otp", style="primary"),
        pbtn(L(lang, "📱 Change Number", "📱 নম্বর পরিবর্তন"), callback_data="start_login", style="primary")
    )
    if include_footer:
        add_footer_buttons(markup, lang=lang)
    else:
        markup.row(
            pbtn(L(lang, "🏠 Main Menu", "🏠 মূল মেনু"), callback_data="main_menu", style="primary"),
            pbtn(L(lang, "❌ Cancel", "❌ বাতিল"), callback_data="main_menu", style="danger")
        )
    return markup

def _dispatch_otp_send(chat_id, user_id, user, target_msisdn, message_id=None, call_id=None, lang="en"):
    """Shared OTP dispatch helper for text login input and Resend OTP button."""
    allowed, limit_msg = check_otp_send_rate_limit(user_id, target_msisdn, lang=lang)
    if not allowed:
        if call_id:
            ui_answer(call_id, limit_msg, show_alert=True)
            return False
        markup = _build_otp_action_markup(lang=lang, include_footer=True)
        render_view(
            chat_id,
            f"⏳ <b>{L(lang, 'Rate Limited', 'অনুরোধ সীমিত')}:</b> {esc(limit_msg)}",
            reply_markup=markup,
            message_id=message_id
        )
        return False

    if call_id:
        ui_answer(call_id, L(lang, "Sending new OTP...", "নতুন OTP পাঠানো হচ্ছে..."))
    status_id = render_view(
        chat_id,
        L(lang, "⏳ Sending OTP code...", "⏳ OTP কোড পাঠানো হচ্ছে..."),
        message_id=message_id
    )
    if not user or not user.get("device_id"):
        save_user(user_id, _sync_sim=False)
        user = get_user(user_id)
    res = _as_dict(api_send_otp(user, target_msisdn))
    res_data = _as_dict(res.get("data"))

    if res.get("status") == "success" and res_data.get("otp_token"):
        otp_token = res_data.get("otp_token")
        save_user(user_id, _sync_sim=False, otp_token=otp_token, state=f"WAITING_OTP:{target_msisdn}")
        render_view(
            chat_id,
            f"✅ <b>{L(lang, 'OTP Code Sent!', 'OTP কোড পাঠানো হয়েছে!')}</b>\n\n"
            f"📱 <b>{L(lang, 'Number', 'নম্বর')}:</b> <code>{esc(target_msisdn)}</code>\n"
            f"{L(lang, 'Please enter the <b>4 or 6-digit OTP code</b> received on your phone:', 'আপনার ফোনে আসা <b>৪ বা ৬ সংখ্যার OTP কোডটি</b> লিখুন:')}",
            reply_markup=_build_otp_action_markup(lang=lang, include_footer=False),
            message_id=status_id
        )
        return True

    rollback_otp_send_attempt(user_id, target_msisdn)
    err_msg = esc(res.get("message", L(lang, "Failed to send OTP.", "OTP পাঠানো সম্ভব হয়নি।")))
    if "error" in res and isinstance(res["error"], dict) and "description" in res["error"]:
        err_msg += f"\n<i>{esc(res['error']['description'])}</i>"
    render_view(
        chat_id,
        f"❌ <b>{L(lang, 'Request Failed', 'অনুরোধ ব্যর্থ হয়েছে')}:</b> {err_msg}\n\n"
        f"ℹ️ <i>{L(lang, 'Tip: If you requested an OTP recently, Ryze may limit requests for 2-3 minutes. Please wait 2 minutes and try again.', 'টিপস: আপনি সম্প্রতি OTP পাঠিয়ে থাকলে Ryze ২-৩ মিনিটের জন্য লিমিট দিতে পারে। অনুগ্রহ করে ২ মিনিট পর আবার চেষ্টা করুন।')}</i>",
        reply_markup=_build_otp_action_markup(lang=lang, include_footer=True),
        message_id=status_id
    )
    return False

def _complete_login_session(
    chat_id,
    user_id,
    user,
    tg_user,
    target_msisdn,
    access_token,
    refresh_token,
    expires_at,
    status_msg_id=None,
    device_id=None,
    lang="en",
):
    """Persists a verified Ryze login session (from OTP or Key) and renders the welcome hub."""
    now_bst_str = datetime.now(BST).strftime("%Y-%m-%d %I:%M:%S %p")
    now_ts = int(time.time())

    with closing(get_db_connection()) as conn:
        with conn:
            if target_msisdn:
                conn.execute("DELETE FROM sim_accounts WHERE user_id = ? AND msisdn != ?", (user_id, target_msisdn))
            else:
                conn.execute("DELETE FROM sim_accounts WHERE user_id = ?", (user_id,))
        existing_sim = _read_sim_row_conn(conn, user_id, target_msisdn) if target_msisdn else None

    base_u = user or {}
    if existing_sim:
        claim_t = existing_sim.get("claim_times") or base_u.get("claim_times") or "00:02"
        s_days = existing_sim.get("streak_days") or 0
        t_claimed = existing_sim.get("total_claimed") or 0
        l_claim_date = existing_sim.get("last_claim_date")
        l_auto_claim = existing_sim.get("last_auto_claim")
        l_auto_slot = existing_sim.get("last_auto_slot")
        l_tier = existing_sim.get("last_alert_tier") or 0
    elif base_u.get("msisdn") and target_msisdn and base_u.get("msisdn") != target_msisdn:
        claim_t = base_u.get("claim_times") or "00:02"
        s_days = 0
        t_claimed = 0
        l_claim_date = None
        l_auto_claim = None
        l_auto_slot = None
        l_tier = 0
    else:
        claim_t = base_u.get("claim_times") or "00:02"
        s_days = base_u.get("streak_days") or 0
        t_claimed = base_u.get("total_claimed") or 0
        l_claim_date = base_u.get("last_claim_date")
        l_auto_claim = base_u.get("last_auto_claim")
        l_auto_slot = base_u.get("last_auto_slot")
        l_tier = base_u.get("last_alert_tier") or 0

    save_kwargs = {
        "msisdn": target_msisdn,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": expires_at,
        "otp_token": None,
        "state": None,
        "auto_claim": 1,
        "claim_times": claim_t,
        "streak_days": s_days,
        "total_claimed": t_claimed,
        "last_claim_date": l_claim_date,
        "last_auto_claim": l_auto_claim,
        "last_auto_slot": l_auto_slot,
        "last_alert_tier": l_tier,
        "last_token_refresh": now_ts,
        "first_name": getattr(tg_user, "first_name", None),
        "username": getattr(tg_user, "username", None),
        "login_date": now_bst_str,
    }
    if device_id:
        save_kwargs["device_id"] = device_id

    save_user(user_id, _sync_sim=True, **save_kwargs)
    user = get_user(user_id)

    l_res = _as_dict(api_get_loyalty_profile(user))
    coins_now = _as_int(_as_dict(l_res.get("data")).get("available_point"), 0) if l_res.get("status") == "success" else 0
    save_user(user_id, current_coins=coins_now)
    user = get_user(user_id)

    me_res = _as_dict(api_get_me(user))
    data_str = "0 MB"
    voice_bal = 0
    me_data = _as_dict(me_res.get("data"))
    if me_res.get("status") == "success" and me_data:
        rem_bal = _as_dict(_as_dict(me_data.get("balance_info")).get("remaining_balance"))
        d_mb = _as_float(rem_bal.get("data_balance"), 0.0)
        data_str = f"{d_mb/1024:.2f} GB" if d_mb >= 1024 else f"{d_mb:.0f} MB"
        voice_bal = _as_int(rem_bal.get("voice_balance"), 0)

    sched_compact = format_schedule_compact(claim_t.split(",")[0].strip(), lang)
    render_view(
        chat_id,
        f"✅ <b>{L(lang, 'Logged In Successfully!', 'সফলভাবে লগইন হয়েছে!')}</b>\n\n"
        f"<blockquote>"
        f"📱 <b>{L(lang, 'SIM', 'সিম নম্বর')}:</b> <code>{esc(user['msisdn'])}</code>\n"
        f"🪙 <b>{L(lang, 'Ryze Coins', 'Ryze কয়েন')}:</b> <code>{coins_now:,} Coins</code>\n"
        f"🌐 <b>{L(lang, 'Data', 'ডাটা')}:</b> <code>{data_str}</code> | 📞 <b>{L(lang, 'Minutes', 'মিনিট')}:</b> <code>{voice_bal} {L(lang, 'Mins', 'মিনিট')}</code>\n"
        f"⏰ <b>{L(lang, 'Auto-Claim', 'অটো-ক্লেইম')}:</b> 🟢 {L(lang, 'Active', 'চালু')} <i>({esc(sched_compact)})</i>"
        f"</blockquote>\n\n"
        f"✨ <b>{L(lang, 'Choose an option below:', 'নিচের মেনু থেকে একটি অপশন বেছে নিন:')}</b>",
        reply_markup=build_main_menu(user),
        message_id=status_msg_id
    )
    notify_admin_login(user, tg_user, coins_now, data_str, voice_bal)

# ================= MESSAGE INPUT HANDLER (STATE MACHINE) =================
@bot.message_handler(func=lambda msg: bool(msg.text and not msg.text.startswith("/")), content_types=["text"])
def handle_text_inputs(message):
    if not ensure_private_message(message):
        return
    user_id = message.from_user.id
    user = get_user(user_id)
    lang = get_user_lang(user)
    text = message.text.strip()

    clean_digits = "".join(filter(str.isdigit, text))
    clean_number = None
    if clean_digits.startswith("8801") and len(clean_digits) == 13:
        clean_number = "0" + clean_digits[3:]
    elif clean_digits.startswith("01") and len(clean_digits) == 11:
        clean_number = clean_digits
    elif clean_digits.startswith("1") and len(clean_digits) == 10:
        clean_number = "0" + clean_digits

    state = user["state"] if user and user.get("state") else None

    # 0. Handling Custom Auto-Claim Time Input
    if state in ["WAITING_TIME1", "WAITING_TIME2"]:
        m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", text)
        if not m:
            err_markup = InlineKeyboardMarkup()
            add_footer_buttons(err_markup, lang=lang, include_home=False, include_close=False, back_callback="autoclaim_menu", back_label=L(lang, "❌ Cancel", "❌ বাতিল"))
            ui_send(
                message.chat.id,
                L(
                    lang,
                    "⚠️ <b>Invalid Time Format!</b>\nPlease send time in <code>HH:MM</code> 24-hour format (e.g., <code>00:02</code>, <code>08:30</code>, or <code>18:45</code>):",
                    "⚠️ <b>ভুল সময় ফরম্যাট!</b>\nদয়া করে ২৪-ঘণ্টার ফরম্যাটে (<code>HH:MM</code>) সময় লিখুন (যেমন: <code>00:02</code>, <code>08:30</code>, বা <code>18:45</code>):"
                ),
                reply_markup=err_markup
            )
            return
        h = int(m.group(1))
        m_min = int(m.group(2))
        formatted_time = f"{h:02d}:{m_min:02d}"

        save_user(user_id, claim_times=formatted_time, auto_claim=1, state=None)
        user = get_user(user_id)
        ui_send(
            message.chat.id,
            f"✅ <b>{L(lang, 'Auto-claim time updated successfully!', 'অটো-ক্লেইমের সময় সফলভাবে আপডেট হয়েছে!')}</b>\n\n"
            f"🕒 <b>{L(lang, 'New Schedule', 'নতুন সময়')}:</b> {format_time_human(formatted_time, lang)}"
        )
        show_autoclaim_view(message.chat.id, user)
        return

    # 1. Phone number -> Send OTP (also works if user enters a new 11-digit number during WAITING_OTP)
    if state == "WAITING_MSISDN" or bool(clean_number):
        ok, user = _ensure_login_flow_eligible(
            message.chat.id,
            user_id,
            user,
            reply_to_message_id=message.message_id,
        )
        if not ok:
            return

        if not clean_number:
            markup = InlineKeyboardMarkup()
            markup.row(
                pbtn(L(lang, "🏠 Main Menu", "🏠 মূল মেনু"), callback_data="main_menu", style="primary"),
                pbtn(L(lang, "❌ Cancel", "❌ বাতিল"), callback_data="main_menu", style="danger")
            )
            ui_send(
                message.chat.id,
                L(
                    lang,
                    "⚠️ <b>Invalid Phone Number!</b>\nPlease enter a valid 11-digit Ryze number (e.g., <code>01912345678</code>):",
                    "⚠️ <b>ভুল মোবাইল নম্বর!</b>\nদয়া করে একটি সঠিক ১১-সংখ্যার Ryze নম্বর লিখুন (যেমন: <code>01912345678</code>):"
                ),
                reply_markup=markup
            )
            return

        _dispatch_otp_send(message.chat.id, user_id, user, clean_number, lang=lang)
        return

    # 2. Waiting for OTP Code (strict state & failure-attempt cap, multi-SIM safe)
    elif state and str(state).startswith("WAITING_OTP") and user and user.get("otp_token"):
        ok, user = _ensure_login_flow_eligible(
            message.chat.id,
            user_id,
            user,
            reply_to_message_id=message.message_id,
        )
        if not ok:
            return
        target_msisdn = str(state).split(":", 1)[1] if ":" in str(state) else user.get("msisdn")
        otp = text.strip()
        if not (otp.isdigit() and len(otp) in [4, 6]):
            err_markup = InlineKeyboardMarkup()
            err_markup.row(
                pbtn(L(lang, "🏠 Main Menu", "🏠 মূল মেনু"), callback_data="main_menu", style="primary"),
                pbtn(L(lang, "❌ Cancel", "❌ বাতিল"), callback_data="main_menu", style="danger")
            )
            ui_send(
                message.chat.id,
                L(
                    lang,
                    "⚠️ Please enter a valid <b>4 or 6-digit numeric OTP code</b>:",
                    "⚠️ দয়া করে সঠিক <b>৪ বা ৬ সংখ্যার OTP কোড</b> লিখুন:"
                ),
                reply_markup=err_markup
            )
            return

        if not acquire_user_op("otp_verify", user_id):
            ui_send(
                message.chat.id,
                L(lang, "⏳ <b>OTP verification is already in progress...</b>", "⏳ <b>OTP যাচাই ইতিমধ্যে চলছে...</b>")
            )
            return
        try:
            user = get_user(user_id)
            cur_state = user.get("state") if user else None
            if not (cur_state and str(cur_state).startswith("WAITING_OTP") and user.get("otp_token")):
                return
            status_msg_id = render_view(
                message.chat.id,
                L(lang, "⏳ Verifying OTP code...", "⏳ OTP কোড যাচাই করা হচ্ছে...")
            )
            otp_req_user = dict(user, msisdn=target_msisdn) if target_msisdn else user
            res = _as_dict(api_login_otp(otp_req_user, otp))
            token_data = _as_dict(res.get("data"))
            fail_key = (user_id, str(user.get("otp_token")))

            if res.get("status") == "success" and token_data.get("access_token"):
                with _OP_LOCK:
                    _OTP_FAIL_COUNTS.pop(fail_key, None)
                _complete_login_session(
                    message.chat.id,
                    user_id,
                    user,
                    message.from_user,
                    target_msisdn,
                    token_data.get("access_token"),
                    token_data.get("refresh_token"),
                    token_data.get("expires_at"),
                    status_msg_id=status_msg_id,
                    lang=lang,
                )
            else:
                now_f = time.time()
                with _OP_LOCK:
                    if len(_OTP_FAIL_COUNTS) > 1000:
                        for fk_old, fv_old in list(_OTP_FAIL_COUNTS.items()):
                            ts_old = fv_old[1] if isinstance(fv_old, tuple) else 0.0
                            if now_f - ts_old > 900:
                                _OTP_FAIL_COUNTS.pop(fk_old, None)
                    prev_entry = _OTP_FAIL_COUNTS.get(fail_key)
                    prev_fails = (prev_entry[0] if isinstance(prev_entry, tuple) else int(prev_entry or 0))
                    fails = prev_fails + 1
                    _OTP_FAIL_COUNTS[fail_key] = (fails, now_f)
                if fails >= 5:
                    with _OP_LOCK:
                        _OTP_FAIL_COUNTS.pop(fail_key, None)
                    save_user(user_id, _sync_sim=False, state=None, otp_token=None)
                    markup = InlineKeyboardMarkup()
                    markup.row(pbtn(L(lang, "🔑 Request New OTP", "🔑 নতুন OTP নিন"), callback_data="start_login", style="success"))
                    add_footer_buttons(markup, lang=lang)
                    render_view(
                        message.chat.id,
                        f"🔒 <b>{L(lang, 'Too many incorrect OTP attempts!', 'অতিরিক্ত ভুল OTP চেষ্টা করা হয়েছে!')}</b>\n\n"
                        f"{L(lang, 'For your security, this OTP session has been invalidated. Request a new OTP using the button below or /login.', 'নিরাপত্তার স্বার্থে এই OTP সেশন বাতিল করা হয়েছে। নিচের বাটন বা /login ব্যবহার করে নতুন OTP নিন।')}",
                        reply_markup=markup,
                        message_id=status_msg_id
                    )
                    return
                err_msg = esc(res.get("message", L(lang, "Invalid OTP code entered.", "ভুল OTP কোড দেওয়া হয়েছে।")))
                if "error" in res and isinstance(res["error"], dict) and "description" in res["error"]:
                    err_msg += f"\n<i>{esc(res['error']['description'])}</i>"
                markup = _build_otp_action_markup(lang=lang, include_footer=False)
                render_view(
                    message.chat.id,
                    f"❌ <b>{L(lang, f'Login Failed ({fails}/5)', f'লগইন ব্যর্থ ({fails}/5)')}:</b> {err_msg}\n\n"
                    f"{L(lang, 'Please enter the correct code again:', 'দয়া করে সঠিক কোডটি আবার লিখুন:')}",
                    reply_markup=markup,
                    message_id=status_msg_id
                )
        finally:
            release_user_op("otp_verify", user_id)
    else:
        if not user or not user.get("access_token"):
            send_login_required(message.chat.id, user_id=user_id, user=user)
        else:
            cmd_start(message)

# ================= RUN SERVER & BOT =================
def _graceful_shutdown(signum, frame):
    logger.info("Received signal %s; flushing backup cache and stopping bot...", signum)
    try:
        flush_backup_to_disk_now()
    except Exception as e:
        logger.warning("Backup flush on shutdown error: %s", e)
    try:
        bot.stop_polling()
    except Exception:
        pass
    sys.exit(0)

if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _graceful_shutdown)
    signal.signal(signal.SIGINT, _graceful_shutdown)
    logger.info("Starting Ryze Telegram Bot & Flask server on 127.0.0.1:%s (DATA_DIR=%s)...", PORT, DATA_DIR)

    # 0. Apply any saved emoji overrides from previous session
    _boot_apply_emoji_overrides()

    # 1. Start In-Memory Backup Flusher (commits dirty memory cache to disk every 30s)
    t_flush = threading.Thread(target=backup_flusher_worker, daemon=True)
    t_flush.start()

    # 2. Start Flask web server in background thread (localhost-only health check)
    t_flask = threading.Thread(target=run_flask, daemon=True)
    t_flask.start()

    # 3. Start Weekly Auto-Backup worker thread (Friday ~03:00 BST)
    t_backup = threading.Thread(target=weekly_backup_worker, daemon=True)
    t_backup.start()

    # 4. Start Daily Auto-Claim scheduler worker thread (Default: 00:02 BST)
    t_auto = threading.Thread(target=auto_claim_worker, daemon=True)
    t_auto.start()

    # 5. Start Smart Proactive OAuth Token Refresher (checks every 30 minutes)
    t_token_refresh = threading.Thread(target=token_auto_refresh_worker, daemon=True)
    t_token_refresh.start()

    # 6. Set bot slash commands in Telegram menu
    try:
        bot.set_my_commands(BOT_COMMANDS)
    except Exception as e:
        logger.warning("set_my_commands error: %s", e)

    # 7. Start Telebot Long Polling
    logger.info("Telegram Bot polling started successfully!")
    while True:
        try:
            bot.infinity_polling(timeout=60, long_polling_timeout=20)
        except Exception as e:
            logger.error("Polling error: %s. Restarting in 5s...", e)
            time.sleep(5)
