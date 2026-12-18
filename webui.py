#!/usr/bin/env python3
"""Ryze Web Management App & REST API.

Run locally with `python3 webui.py` or in production with
`gunicorn -w 1 --threads 8 "webui:create_app(start_daemons=True)"`.
"""

import hmac
import json
import os
import sys
import secrets

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import threading
import time
import uuid
from datetime import datetime, timedelta
from functools import wraps

from flask import (
    Blueprint,
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from pymongo import ASCENDING, DESCENDING, MongoClient

try:
    import certifi
except ImportError:
    certifi = None

import ryze_api


def _load_dotenv_file():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.isfile(env_path):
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
    except Exception:
        pass


_load_dotenv_file()

BST = ryze_api.BST

web_bp = Blueprint(
    "webui",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/static",
)

# ================= DB & AUTH STATE =================
_db_lock = threading.RLock()
_mongo_client = None
_mongo_db = None
_users_col = None
_bot_settings_col = None
_sim_accounts_col = None
_expired_session_alerts_col = None
_daily_claim_records_col = None

_daemons_lock = threading.Lock()
_daemons_started = False

_pending_otp_lock = threading.Lock()
_pending_otp_sessions = {}

_login_attempts_lock = threading.Lock()
_login_attempts = {}  # ip -> [count, blocked_until_ts]

_generated_web_password = None
_generated_secret_key = None


def _get_web_credentials():
    global _generated_web_password
    user = os.environ.get("WEB_ADMIN_USER", "admin").strip() or "admin"
    pw = os.environ.get("WEB_ADMIN_PASSWORD", "").strip()
    if not pw:
        if _generated_web_password is None:
            _generated_web_password = secrets.token_urlsafe(12)
            print(
                "\n[WebUI] WARNING: WEB_ADMIN_PASSWORD is not set in environment.\n"
                f"[WebUI] Generated temporary login -> Username: {user} | Password: {_generated_web_password}\n"
            )
        pw = _generated_web_password
    return user, pw


def get_flask_secret_key():
    global _generated_secret_key
    env_key = os.environ.get("FLASK_SECRET_KEY", "").strip()
    if env_key:
        return env_key
    if _generated_secret_key is None:
        _generated_secret_key = secrets.token_hex(32)
    return _generated_secret_key


def _get_default_owner_id():
    return 1


def inject_db_collections(
    mongo_db=None,
    users_col=None,
    bot_settings_col=None,
    sim_accounts_col=None,
    expired_session_alerts_col=None,
    daily_claim_records_col=None,
    lock=None,
):
    global _mongo_db, _users_col, _bot_settings_col
    global _sim_accounts_col, _expired_session_alerts_col, _daily_claim_records_col, _db_lock
    _mongo_db = mongo_db
    _users_col = users_col
    _bot_settings_col = bot_settings_col
    _sim_accounts_col = sim_accounts_col
    _expired_session_alerts_col = expired_session_alerts_col
    _daily_claim_records_col = daily_claim_records_col
    if lock is not None:
        _db_lock = lock


def init_standalone_db():
    global _mongo_client, _mongo_db
    global _users_col, _bot_settings_col
    global _sim_accounts_col, _expired_session_alerts_col, _daily_claim_records_col

    if _users_col is not None:
        return

    uri = os.environ.get("MONGODB_URI", "").strip()
    db_name = os.environ.get("MONGODB_DB", "ryze_bot").strip() or "ryze_bot"
    if not uri:
        raise RuntimeError("MONGODB_URI environment variable is required.")

    kwargs = {"serverSelectionTimeoutMS": 15000, "connectTimeoutMS": 15000, "socketTimeoutMS": 20000}
    uri_lower = uri.lower()
    if certifi and ("mongodb+srv://" in uri_lower or "tls=true" in uri_lower or "ssl=true" in uri_lower):
        kwargs["tlsCAFile"] = certifi.where()

    _mongo_client = MongoClient(uri, **kwargs)
    _mongo_db = _mongo_client.get_default_database(default=db_name)
    _users_col = _mongo_db["users"]
    _bot_settings_col = _mongo_db["bot_settings"]
    _sim_accounts_col = _mongo_db["sim_accounts"]
    _expired_session_alerts_col = _mongo_db["expired_session_alerts"]
    _daily_claim_records_col = _mongo_db["daily_claim_records"]

    _users_col.create_index([("user_id", ASCENDING)], unique=True)
    _bot_settings_col.create_index([("key", ASCENDING)], unique=True)
    _sim_accounts_col.create_index([("msisdn", ASCENDING)], unique=True)
    _sim_accounts_col.create_index([("user_id", ASCENDING)])
    _expired_session_alerts_col.create_index([("user_id", ASCENDING), ("msisdn", ASCENDING)], unique=True)
    _daily_claim_records_col.create_index([("msisdn", ASCENDING)], unique=True)


def _ensure_db():
    if _users_col is None:
        init_standalone_db()


def _active_session_filter():
    return {
        "access_token": {"$ne": None},
        "$or": [
            {"session_status": "active"},
            {"session_status": None},
            {"session_status": {"$exists": False}},
        ],
    }


# ================= DB HELPERS =================

def _parse_schedule_time_24h(raw_val):
    """Parses 12-hour ('02:30 PM') or 24-hour ('14:30') time into canonical 'HH:MM'."""
    s = str(raw_val or "").strip().upper()
    for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%H:%M")
        except ValueError:
            continue
    return None


def _format_schedule_time_12h(hhmm):
    """Formats canonical 'HH:MM' (or already-12h string) into 'hh:mm AM/PM'."""
    parsed = _parse_schedule_time_24h(hhmm)
    if not parsed:
        return "12:05 PM"
    return datetime.strptime(parsed, "%H:%M").strftime("%I:%M %p")


def _get_setting(key, default=None):
    _ensure_db()
    with _db_lock:
        doc = _bot_settings_col.find_one({"key": key}, {"_id": 0, "value": 1})
        return doc["value"] if doc and "value" in doc else default


def _set_setting(key, value):
    _ensure_db()
    with _db_lock:
        _bot_settings_col.update_one(
            {"key": key},
            {"$set": {"key": key, "value": str(value)}},
            upsert=True,
        )


def _clear_expired_alert(user_id, msisdn=None):
    _ensure_db()
    with _db_lock:
        if msisdn:
            _expired_session_alerts_col.delete_many({"user_id": user_id, "msisdn": str(msisdn)})
        else:
            _expired_session_alerts_col.delete_many({"user_id": user_id})


def _update_sim_tokens(user_id, msisdn, access_token, refresh_token, expires_at=None):
    if not access_token:
        return
    _ensure_db()
    fields = {"access_token": access_token, "session_status": "active"}
    if refresh_token is not None:
        fields["refresh_token"] = refresh_token
    if expires_at is not None:
        fields["expires_at"] = expires_at
    with _db_lock:
        if msisdn:
            _sim_accounts_col.update_many({"user_id": user_id, "msisdn": msisdn}, {"$set": fields})
            _users_col.update_many({"user_id": user_id, "msisdn": msisdn}, {"$set": fields})
        else:
            _users_col.update_many({"user_id": user_id}, {"$set": fields})
    _clear_expired_alert(user_id, msisdn)


def _invalidate_expired_session(user, status="expired"):
    if not isinstance(user, dict):
        return
    _ensure_db()
    user_id = user.get("user_id")
    msisdn = user.get("msisdn")
    if not user_id:
        return
    with _db_lock:
        sim_filter = {"user_id": user_id, "msisdn": msisdn} if msisdn else {"user_id": user_id}
        _sim_accounts_col.update_many(
            sim_filter,
            {
                "$set": {
                    "access_token": None,
                    "refresh_token": None,
                    "expires_at": None,
                    "otp_token": None,
                    "is_active": 0,
                    "session_status": status,
                }
            },
        )
        next_sim = _sim_accounts_col.find_one(
            {"user_id": user_id, **_active_session_filter()},
            sort=[("_id", ASCENDING)],
        )
        if next_sim:
            _sim_accounts_col.update_one({"_id": next_sim["_id"]}, {"$set": {"is_active": 1}})
            u_set = {
                "msisdn": next_sim["msisdn"],
                "access_token": next_sim["access_token"],
                "refresh_token": next_sim.get("refresh_token"),
                "expires_at": next_sim.get("expires_at"),
                "otp_token": next_sim.get("otp_token"),
                "session_status": "active",
            }
            if next_sim.get("device_id") is not None:
                u_set["device_id"] = next_sim.get("device_id")
            _users_col.update_one({"user_id": user_id}, {"$set": u_set})
        else:
            _users_col.update_one(
                {"user_id": user_id},
                {
                    "$set": {
                        "access_token": None,
                        "refresh_token": None,
                        "expires_at": None,
                        "otp_token": None,
                        "state": None,
                        "session_status": status,
                    }
                },
            )


def _sync_sim_coins(user_id, msisdn, coins):
    if coins is None:
        return
    _ensure_db()
    try:
        coins_val = int(coins)
    except Exception:
        return
    with _db_lock:
        if msisdn:
            _sim_accounts_col.update_many(
                {"user_id": user_id, "msisdn": msisdn},
                {"$set": {"current_coins": coins_val}},
            )
            _users_col.update_many(
                {"user_id": user_id, "$or": [{"msisdn": msisdn}, {"msisdn": None}]},
                {"$set": {"current_coins": coins_val}},
            )
        else:
            _users_col.update_many({"user_id": user_id}, {"$set": {"current_coins": coins_val}})


def _add_or_update_sim(user_id, msisdn, access_token, refresh_token, expires_at=None, device_id=None, otp_token=None):
    _ensure_db()
    now_str = datetime.now(BST).strftime("%Y-%m-%d %I:%M %p")
    with _db_lock:
        existing_sim = _sim_accounts_col.find_one({"msisdn": msisdn}, {"_id": 1})
        if existing_sim:
            sim_set = {
                "user_id": user_id,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_at": expires_at,
                "is_active": 1,
                "session_status": "active",
            }
            if device_id is not None:
                sim_set["device_id"] = device_id
            if otp_token is not None:
                sim_set["otp_token"] = otp_token
            _sim_accounts_col.update_one({"msisdn": msisdn}, {"$set": sim_set})
        else:
            _sim_accounts_col.insert_one(
                {
                    "user_id": user_id,
                    "msisdn": msisdn,
                    "otp_token": otp_token,
                    "access_token": access_token,
                    "refresh_token": refresh_token,
                    "expires_at": expires_at,
                    "device_id": device_id or str(uuid.uuid4()),
                    "is_active": 1,
                    "created_at": now_str,
                    "current_coins": 0,
                    "total_claimed": 0,
                    "streak_days": 0,
                    "last_claim_date": None,
                    "last_claim_coins": 0,
                    "last_auto_claim": None,
                    "session_status": "active",
                }
            )
        _sim_accounts_col.update_many(
            {"user_id": user_id, "msisdn": {"$ne": msisdn}},
            {"$set": {"is_active": 0}},
        )

        existing_user = _users_col.find_one({"user_id": user_id}, {"_id": 1})
        if not existing_user:
            _users_col.insert_one(
                {
                    "user_id": user_id,
                    "msisdn": msisdn,
                    "access_token": access_token,
                    "refresh_token": refresh_token,
                    "expires_at": expires_at,
                    "device_id": device_id or str(uuid.uuid4()),
                    "otp_token": otp_token,
                    "auto_claim": 0,
                    "claim_times": "00:00,12:00",
                    "streak_days": 0,
                    "total_claimed": 0,
                    "current_coins": 0,
                    "login_date": now_str,
                    "session_status": "active",
                }
            )
        else:
            u_set = {
                "msisdn": msisdn,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_at": expires_at,
                "session_status": "active",
            }
            if device_id is not None:
                u_set["device_id"] = device_id
            if otp_token is not None:
                u_set["otp_token"] = otp_token
            _users_col.update_one({"user_id": user_id}, {"$set": u_set})
    _clear_expired_alert(user_id, msisdn)


def _switch_active_sim(user_id, msisdn):
    _ensure_db()
    with _db_lock:
        sim = _sim_accounts_col.find_one({"user_id": user_id, "msisdn": msisdn, **_active_session_filter()})
        if not sim:
            return False
        _sim_accounts_col.update_many({"user_id": user_id}, {"$set": {"is_active": 0}})
        _sim_accounts_col.update_one({"_id": sim["_id"]}, {"$set": {"is_active": 1}})
        u_set = {
            "msisdn": sim["msisdn"],
            "access_token": sim["access_token"],
            "refresh_token": sim.get("refresh_token"),
            "expires_at": sim.get("expires_at"),
            "otp_token": sim.get("otp_token"),
            "session_status": "active",
        }
        if sim.get("device_id") is not None:
            u_set["device_id"] = sim.get("device_id")
        if (sim.get("current_coins") or 0) > 0:
            u_set["current_coins"] = sim.get("current_coins")
        _users_col.update_one({"user_id": user_id}, {"$set": u_set})
    return True


def _delete_sim_account(user_id, msisdn):
    _ensure_db()
    with _db_lock:
        _sim_accounts_col.delete_many({"user_id": user_id, "msisdn": msisdn})
        _expired_session_alerts_col.delete_many({"user_id": user_id, "msisdn": str(msisdn or "unknown")})
        next_sim = _sim_accounts_col.find_one(
            {"user_id": user_id, **_active_session_filter()},
            sort=[("_id", ASCENDING)],
        )
        if next_sim:
            _sim_accounts_col.update_one({"_id": next_sim["_id"]}, {"$set": {"is_active": 1}})
            u_set = {
                "msisdn": next_sim["msisdn"],
                "access_token": next_sim["access_token"],
                "refresh_token": next_sim.get("refresh_token"),
                "expires_at": next_sim.get("expires_at"),
                "otp_token": next_sim.get("otp_token"),
                "session_status": "active",
            }
            if next_sim.get("device_id") is not None:
                u_set["device_id"] = next_sim.get("device_id")
            _users_col.update_one({"user_id": user_id}, {"$set": u_set})
        else:
            _users_col.update_one(
                {"user_id": user_id},
                {
                    "$set": {
                        "msisdn": None,
                        "access_token": None,
                        "refresh_token": None,
                        "expires_at": None,
                        "otp_token": None,
                        "session_status": "logged_out",
                    }
                },
            )


def _get_all_sims_raw():
    _ensure_db()
    with _db_lock:
        sims = list(_sim_accounts_col.find({}, {"_id": 0}).sort([("is_active", DESCENDING), ("_id", ASCENDING)]))
        users = list(_users_col.find({}, {"_id": 0}))
    users_map = {u.get("user_id"): u for u in users if u.get("user_id") is not None}

    rows = []
    seen_msisdns = set()
    for s in sims:
        m = s.get("msisdn")
        if m:
            seen_msisdns.add(m)
        u = users_map.get(s.get("user_id")) or {}
        is_conn = bool(s.get("access_token")) and (s.get("session_status") in (None, "", "active"))
        rows.append(
            {
                "user_id": s.get("user_id"),
                "msisdn": m,
                "access_token": s.get("access_token"),
                "refresh_token": s.get("refresh_token"),
                "expires_at": s.get("expires_at"),
                "device_id": s.get("device_id") or u.get("device_id") or str(uuid.uuid4()),
                "otp_token": s.get("otp_token"),
                "is_active": s.get("is_active") or 0,
                "session_status": "active" if is_conn else (s.get("session_status") or "logged_out"),
                "current_coins": s.get("current_coins") if s.get("current_coins") else (u.get("current_coins") or 0),
                "total_claimed": s.get("total_claimed") if s.get("total_claimed") else (u.get("total_claimed") or 0),
                "streak_days": s.get("streak_days") if s.get("streak_days") else (u.get("streak_days") or 0),
                "last_claim_date": s.get("last_claim_date") or u.get("last_claim_date") or "",
                "last_auto_claim": s.get("last_auto_claim") or u.get("last_auto_claim") or "",
                "created_at": s.get("created_at") or u.get("login_date") or "",
                "first_name": u.get("first_name"),
                "username": u.get("username"),
                "auto_claim": u.get("auto_claim") if u.get("auto_claim") is not None else 0,
            }
        )

    for u in users:
        m = u.get("msisdn")
        if not m or m in seen_msisdns:
            continue
        is_conn = bool(u.get("access_token")) and (u.get("session_status") in (None, "", "active"))
        rows.append(
            {
                "user_id": u.get("user_id"),
                "msisdn": m,
                "access_token": u.get("access_token"),
                "refresh_token": u.get("refresh_token"),
                "expires_at": u.get("expires_at"),
                "device_id": u.get("device_id") or str(uuid.uuid4()),
                "otp_token": u.get("otp_token"),
                "is_active": 1 if is_conn else 0,
                "session_status": "active" if is_conn else (u.get("session_status") or "logged_out"),
                "current_coins": u.get("current_coins") or 0,
                "total_claimed": u.get("total_claimed") or 0,
                "streak_days": u.get("streak_days") or 0,
                "last_claim_date": u.get("last_claim_date") or "",
                "last_auto_claim": u.get("last_auto_claim") or "",
                "created_at": u.get("login_date") or "",
                "first_name": u.get("first_name"),
                "username": u.get("username"),
                "auto_claim": u.get("auto_claim") if u.get("auto_claim") is not None else 0,
            }
        )
    return rows


def _sanitize_sim(sim):
    if not sim:
        return None
    m = sim.get("msisdn") or ""
    return {
        "user_id": sim.get("user_id"),
        "msisdn": m,
        "local_msisdn": ryze_api.format_local_msisdn(m),
        "device_id": sim.get("device_id"),
        "is_active": bool(sim.get("is_active")),
        "connected": bool(sim.get("access_token")) and sim.get("session_status") == "active",
        "session_status": sim.get("session_status") or "logged_out",
        "expires_at": sim.get("expires_at"),
        "current_coins": sim.get("current_coins") or 0,
        "total_claimed": sim.get("total_claimed") or 0,
        "streak_days": sim.get("streak_days") or 0,
        "last_claim_date": sim.get("last_claim_date") or "",
        "last_auto_claim": sim.get("last_auto_claim") or "",
        "created_at": sim.get("created_at") or "",
        "owner_name": sim.get("first_name") or sim.get("username") or str(sim.get("user_id") or ""),
        "auto_claim": bool(sim.get("auto_claim", 0)),
    }


def _resolve_sim(msisdn=None, require_active=True):
    rows = _get_all_sims_raw()
    if msisdn:
        norm = ryze_api.normalize_msisdn(msisdn)
        for r in rows:
            if r.get("msisdn") == norm or r.get("msisdn") == msisdn:
                if require_active and not (r.get("access_token") and r.get("session_status") == "active"):
                    return None
                return r
        return None
    # Pick active connected SIM first
    for r in rows:
        if r.get("is_active") and r.get("access_token") and r.get("session_status") == "active":
            return r
    for r in rows:
        if r.get("access_token") and r.get("session_status") == "active":
            return r
    return None if require_active else (rows[0] if rows else None)


def _api_callbacks():
    return {
        "on_refresh": lambda u, acc, ref, exp: _update_sim_tokens(u.get("user_id"), u.get("msisdn"), acc, ref, exp),
        "on_expired": lambda u: _invalidate_expired_session(u, status="expired"),
    }


def _get_daily_claim_record(msisdn):
    if not msisdn:
        return None
    _ensure_db()
    today_bst = datetime.now(BST).strftime("%Y-%m-%d")
    with _db_lock:
        doc = _daily_claim_records_col.find_one({"msisdn": str(msisdn)}, {"_id": 0})
    if not doc or doc.get("claim_date") != today_bst:
        return None
    return doc


def _mark_msisdn_claimed_today(msisdn, coins_gained=0, last_balance=0):
    if not msisdn:
        return
    _ensure_db()
    today_bst = datetime.now(BST).strftime("%Y-%m-%d")
    now_str = datetime.now(BST).strftime("%Y-%m-%d %I:%M %p")
    with _db_lock:
        _daily_claim_records_col.update_one(
            {"msisdn": str(msisdn)},
            {
                "$set": {
                    "msisdn": str(msisdn),
                    "claim_date": today_bst,
                    "claimed_at": now_str,
                    "coins_gained": ryze_api.safe_int(coins_gained, 0),
                    "last_balance": ryze_api.safe_int(last_balance, 0),
                }
            },
            upsert=True,
        )


def _update_user_streak(user_id, coins_gained, msisdn=None, current_coins=None, last_auto_claim=None):
    _ensure_db()
    today = datetime.now(BST).strftime("%Y-%m-%d")
    yesterday = (datetime.now(BST) - timedelta(days=1)).strftime("%Y-%m-%d")
    with _db_lock:
        u_doc = _users_col.find_one({"user_id": user_id}, {"_id": 0})
        if not u_doc:
            return 1, coins_gained
        last_date = u_doc.get("last_claim_date") or ""
        streak = u_doc.get("streak_days") or 0
        total = u_doc.get("total_claimed") or 0
        if last_date == today:
            new_streak = streak if streak > 0 else 1
        elif last_date == yesterday:
            new_streak = streak + 1
        else:
            new_streak = 1
        new_total = total + coins_gained
        u_set = {
            "streak_days": new_streak,
            "total_claimed": new_total,
            "last_claim_date": today,
            "last_claim_coins": coins_gained,
        }
        if current_coins is not None:
            u_set["current_coins"] = ryze_api.safe_int(current_coins, 0)
        if last_auto_claim is not None:
            u_set["last_auto_claim"] = last_auto_claim
        _users_col.update_one({"user_id": user_id}, {"$set": u_set})

        if msisdn:
            s_doc = _sim_accounts_col.find_one({"user_id": user_id, "msisdn": msisdn}, {"_id": 0})
            if s_doc:
                s_last = s_doc.get("last_claim_date") or ""
                s_streak = s_doc.get("streak_days") or 0
                s_total = s_doc.get("total_claimed") or 0
                if s_last == today:
                    s_new_streak = s_streak if s_streak > 0 else 1
                elif s_last == yesterday:
                    s_new_streak = s_streak + 1
                else:
                    s_new_streak = 1
                s_set = {
                    "streak_days": s_new_streak,
                    "total_claimed": s_total + coins_gained,
                    "last_claim_date": today,
                    "last_claim_coins": coins_gained,
                }
                if current_coins is not None:
                    s_set["current_coins"] = ryze_api.safe_int(current_coins, 0)
                if last_auto_claim is not None:
                    s_set["last_auto_claim"] = last_auto_claim
                _sim_accounts_col.update_one({"user_id": user_id, "msisdn": msisdn}, {"$set": s_set})
    return new_streak, new_total


def _compute_fleet_totals():
    _ensure_db()
    with _db_lock:
        users = list(_users_col.find({}, {"_id": 0}))
        active_sims = list(
            _sim_accounts_col.find(
                _active_session_filter(),
                {"_id": 0, "user_id": 1, "msisdn": 1, "current_coins": 1},
            )
        )
    total_harvested = sum((u.get("total_claimed") or 0) for u in users)
    user_sim_map = {}
    for s in active_sims:
        user_sim_map.setdefault(s.get("user_id"), []).append(s.get("current_coins") or 0)

    fleet_coins = 0
    for u in users:
        uid = u.get("user_id")
        if uid in user_sim_map:
            vals = user_sim_map[uid]
            if len(vals) == 1 and vals[0] == 0 and (u.get("current_coins") or 0) > 0:
                fleet_coins += u.get("current_coins") or 0
            else:
                fleet_coins += sum(vals)
        else:
            fleet_coins += u.get("current_coins") or 0
    return fleet_coins, total_harvested


# ================= AUTH & CSRF DECORATORS =================

def _get_client_ip():
    fwd = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return fwd or request.remote_addr or "unknown"


def _is_authenticated():
    return bool(session.get("webui_auth") is True)


def _get_csrf_token():
    tok = session.get("csrf_token")
    if not tok:
        tok = secrets.token_urlsafe(24)
        session["csrf_token"] = tok
    return tok


def require_auth(api_mode=True, check_csrf=False):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not _is_authenticated():
                if api_mode:
                    return jsonify({"ok": False, "error": "Authentication required"}), 401
                return redirect(url_for("webui.login_page"))
            if check_csrf and request.method in ("POST", "PUT", "PATCH", "DELETE"):
                expected = session.get("csrf_token") or ""
                provided = request.headers.get("X-CSRF-Token", "")
                if not expected or not hmac.compare_digest(expected, provided):
                    return jsonify({"ok": False, "error": "Invalid CSRF token"}), 403
            return fn(*args, **kwargs)
        return wrapper
    return decorator


# ================= PAGE ROUTES =================

@web_bp.route("/")
def index():
    if not _is_authenticated():
        return render_template("login.html"), 200
    return render_template(
        "dashboard.html",
        csrf_token=_get_csrf_token(),
        admin_user=session.get("webui_user", "admin"),
    ), 200


@web_bp.route("/login")
def login_page():
    if _is_authenticated():
        return redirect(url_for("webui.index"))
    return render_template("login.html"), 200


# ================= AUTH API =================

@web_bp.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    ip = _get_client_ip()
    now = time.time()
    with _login_attempts_lock:
        rec = _login_attempts.get(ip)
        if rec and rec[1] > now:
            wait_sec = int(rec[1] - now) + 1
            return jsonify({"ok": False, "error": f"Too many failed attempts. Retry in {wait_sec}s."}), 429

    data = request.get_json(silent=True) or {}
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    expected_user, expected_pw = _get_web_credentials()

    valid_user = hmac.compare_digest(username, expected_user)
    valid_pw = hmac.compare_digest(password, expected_pw)

    if not (valid_user and valid_pw):
        with _login_attempts_lock:
            cnt, blocked = _login_attempts.get(ip, [0, 0])
            cnt += 1
            blocked_until = (now + 60) if cnt >= 8 else 0
            if cnt >= 8:
                cnt = 0
            _login_attempts[ip] = [cnt, blocked_until]
        return jsonify({"ok": False, "error": "Invalid username or password"}), 401

    with _login_attempts_lock:
        _login_attempts.pop(ip, None)

    session.clear()
    session["webui_auth"] = True
    session["webui_user"] = expected_user
    session["csrf_token"] = secrets.token_urlsafe(24)
    return jsonify({"ok": True, "csrf_token": session["csrf_token"]})


@web_bp.route("/api/auth/logout", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_auth_logout():
    session.clear()
    return jsonify({"ok": True})


# ================= OVERVIEW & SIM FLEET API =================

@web_bp.route("/api/overview")
@require_auth(api_mode=True)
def api_overview():
    rows = _get_all_sims_raw()
    sims = [_sanitize_sim(r) for r in rows]
    active_count = sum(1 for s in sims if s["connected"])
    expired_count = len(sims) - active_count
    fleet_coins, total_harvested = _compute_fleet_totals()
    active_sim = _sanitize_sim(_resolve_sim(request.args.get("msisdn"), require_active=False))
    return jsonify(
        {
            "ok": True,
            "fleet": {
                "total_sims": len(sims),
                "active_sims": active_count,
                "inactive_sims": expired_count,
                "fleet_coins": fleet_coins,
                "total_harvested": total_harvested,
                "auto_claim_enabled": _get_setting("auto_claim_enabled", "0"),
                "auto_claim_time": _format_schedule_time_12h(_get_setting("auto_claim_time", "12:05")),
                "auto_claim_time_24h": _parse_schedule_time_24h(_get_setting("auto_claim_time", "12:05")) or "12:05",
                "max_sim_limit": _get_setting("max_sim_limit", "4"),
                "bst_now": datetime.now(BST).strftime("%d %b %Y, %I:%M:%S %p"),
            },
            "sims": sims,
            "selected_sim": active_sim,
        }
    )


@web_bp.route("/api/sims")
@require_auth(api_mode=True)
def api_list_sims():
    sims = [_sanitize_sim(r) for r in _get_all_sims_raw()]
    return jsonify({"ok": True, "sims": sims})


@web_bp.route("/api/sims/otp/send", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_sim_send_otp():
    data = request.get_json(silent=True) or {}
    raw_msisdn = str(data.get("msisdn", "")).strip()
    norm = ryze_api.normalize_msisdn(raw_msisdn)
    if not (norm.startswith("8801") and len(norm) == 13):
        return jsonify({"ok": False, "error": "Enter a valid Bangladeshi Ryze number (e.g., 01XXXXXXXXX)."}), 400

    existing = _resolve_sim(norm, require_active=False)
    device_id = (existing or {}).get("device_id") or str(uuid.uuid4())
    temp_user = {"msisdn": norm, "device_id": device_id}
    res = ryze_api.api_send_otp(temp_user, norm)

    if res.get("status") == "success" and isinstance(res.get("data"), dict) and res["data"].get("otp_token"):
        otp_token = res["data"]["otp_token"]
        with _pending_otp_lock:
            _pending_otp_sessions[norm] = {
                "otp_token": otp_token,
                "device_id": device_id,
                "created_at": time.time(),
            }
        return jsonify(
            {
                "ok": True,
                "msisdn": norm,
                "local_msisdn": ryze_api.format_local_msisdn(norm),
                "message": f"OTP sent to {ryze_api.format_local_msisdn(norm)}",
            }
        )

    return jsonify({"ok": False, "error": ryze_api.extract_api_message(res, "Failed to send OTP")}), 400


@web_bp.route("/api/sims/otp/verify", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_sim_verify_otp():
    data = request.get_json(silent=True) or {}
    norm = ryze_api.normalize_msisdn(str(data.get("msisdn", "")).strip())
    otp = str(data.get("otp", "")).strip()
    owner_raw = data.get("user_id")
    owner_id = int(owner_raw) if str(owner_raw or "").isdigit() else _get_default_owner_id()

    if not (otp.isdigit() and len(otp) in (4, 6)):
        return jsonify({"ok": False, "error": "OTP must be 4 or 6 digits."}), 400

    with _pending_otp_lock:
        pending = _pending_otp_sessions.get(norm)
    if not pending or (time.time() - pending["created_at"]) > 600:
        return jsonify({"ok": False, "error": "OTP session expired or not found. Request a new OTP."}), 400

    temp_user = {
        "msisdn": norm,
        "device_id": pending["device_id"],
        "otp_token": pending["otp_token"],
    }
    res = ryze_api.api_login_otp(temp_user, otp)
    if res.get("status") == "success" and isinstance(res.get("data"), dict):
        td = res["data"]
        acc = td.get("access_token")
        ref = td.get("refresh_token")
        exp = td.get("expires_at")
        if not acc:
            return jsonify({"ok": False, "error": "Login response missing access_token"}), 502

        _add_or_update_sim(
            owner_id,
            norm,
            acc,
            ref,
            expires_at=exp,
            device_id=pending["device_id"],
            otp_token=pending["otp_token"],
        )
        with _pending_otp_lock:
            _pending_otp_sessions.pop(norm, None)

        sim = _resolve_sim(norm, require_active=False)
        if sim:
            l_res = ryze_api.api_get_loyalty_profile(sim, **_api_callbacks())
            if l_res.get("status") == "success" and isinstance(l_res.get("data"), dict):
                pts = l_res["data"].get("available_point")
                if pts is not None:
                    _sync_sim_coins(owner_id, norm, pts)
                    sim["current_coins"] = ryze_api.safe_int(pts, 0)

        return jsonify({"ok": True, "sim": _sanitize_sim(sim), "message": "SIM connected successfully."})

    return jsonify({"ok": False, "error": ryze_api.extract_api_message(res, "Invalid OTP")}), 400


@web_bp.route("/api/sims/switch", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_sim_switch():
    data = request.get_json(silent=True) or {}
    norm = ryze_api.normalize_msisdn(data.get("msisdn"))
    sim = _resolve_sim(norm, require_active=True)
    if not sim:
        return jsonify({"ok": False, "error": "Active SIM not found"}), 404
    ok = _switch_active_sim(sim["user_id"], sim["msisdn"])
    return jsonify({"ok": ok})


@web_bp.route("/api/sims/refresh", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_sim_refresh():
    data = request.get_json(silent=True) or {}
    norm = ryze_api.normalize_msisdn(data.get("msisdn"))
    sim = _resolve_sim(norm, require_active=True)
    if not sim:
        return jsonify({"ok": False, "error": "Active SIM not found"}), 404

    res = ryze_api.api_refresh_token(
        sim,
        persist=True,
        on_refresh=lambda u, a, r, e: _update_sim_tokens(u.get("user_id"), u.get("msisdn"), a, r, e),
    )
    if res.get("status") == "success":
        return jsonify({"ok": True, "message": "Session token refreshed."})
    if ryze_api.is_auth_error(res):
        _invalidate_expired_session(sim, status="expired")
        return jsonify({"ok": False, "error": "Session expired on Ryze servers. Re-login required."}), 401
    return jsonify({"ok": False, "error": ryze_api.extract_api_message(res, "Refresh failed")}), 400


@web_bp.route("/api/sims/logout", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_sim_logout():
    data = request.get_json(silent=True) or {}
    norm = ryze_api.normalize_msisdn(data.get("msisdn"))
    sim = _resolve_sim(norm, require_active=False)
    if not sim:
        return jsonify({"ok": False, "error": "SIM not found"}), 404

    if sim.get("access_token"):
        try:
            ryze_api.api_logout(sim)
        except Exception:
            pass
    _invalidate_expired_session(sim, status="logged_out")
    return jsonify({"ok": True, "message": "SIM logged out."})


@web_bp.route("/api/sims/<msisdn>", methods=["DELETE"])
@require_auth(api_mode=True, check_csrf=True)
def api_sim_delete(msisdn):
    norm = ryze_api.normalize_msisdn(msisdn)
    sim = _resolve_sim(norm, require_active=False)
    if not sim:
        return jsonify({"ok": False, "error": "SIM not found"}), 404
    _delete_sim_account(sim["user_id"], sim["msisdn"])
    return jsonify({"ok": True})


# ================= SIM DASHBOARD, BALANCE & PURCHASES =================

@web_bp.route("/api/sim/dashboard")
@require_auth(api_mode=True)
def api_sim_dashboard():
    msisdn = request.args.get("msisdn")
    force_sync = request.args.get("force_sync") in ("1", "true", "yes")
    sim = _resolve_sim(msisdn, require_active=True)
    if not sim:
        return jsonify({"ok": False, "error": "No connected active SIM selected."}), 404

    cbs = _api_callbacks()
    bal_res = ryze_api.api_get_balance(sim, force_sync=force_sync, **cbs)
    me_res = ryze_api.api_get_me(sim, force_sync=force_sync, **cbs)
    loy_res = ryze_api.api_get_loyalty_profile(sim, **cbs)

    if ryze_api.is_auth_error(bal_res) or ryze_api.is_auth_error(me_res) or ryze_api.is_auth_error(loy_res):
        return jsonify({"ok": False, "auth_expired": True, "error": "Ryze session expired. Please re-login."}), 401

    roaming_res = ryze_api.api_get_roaming_status(sim, force_sync=force_sync, **cbs)
    checkin_res = ryze_api.api_get_daily_checkin_gamification(sim, **cbs)

    summary = ryze_api.extract_balance_summary(me_res, bal_res, loy_res)
    coins_now = summary["loyalty"]["available_point"]
    if isinstance(loy_res, dict) and loy_res.get("status") == "success":
        _sync_sim_coins(sim.get("user_id"), sim.get("msisdn"), coins_now)
        sim["current_coins"] = coins_now

    roaming_status = "Unknown"
    if isinstance(roaming_res, dict) and roaming_res.get("status") == "success" and isinstance(roaming_res.get("data"), dict):
        roaming_status = roaming_res["data"].get("status") or "Inactive"

    checkin_info = {}
    if isinstance(checkin_res, dict) and checkin_res.get("status") == "success" and isinstance(checkin_res.get("data"), dict):
        c_data = checkin_res["data"]
        daily_data = c_data.get("daily_checkin_gamification_data") or c_data
        checkin_info = {
            "current": daily_data.get("current_checkin_count", 0),
            "target": daily_data.get("target_checkin_count", 7),
        }

    claimed_today = _get_daily_claim_record(sim.get("msisdn"))
    return jsonify(
        {
            "ok": True,
            "sim": _sanitize_sim(sim),
            "summary": summary,
            "roaming_status": roaming_status,
            "checkin": checkin_info,
            "claimed_today": claimed_today,
        }
    )


@web_bp.route("/api/products")
@require_auth(api_mode=True)
def api_products():
    msisdn = request.args.get("msisdn")
    force_sync = request.args.get("force_sync") in ("1", "true", "yes")
    sim = _resolve_sim(msisdn, require_active=True)

    cbs = _api_callbacks() if sim else {}
    prod_res = ryze_api.api_get_products(sim, force_sync=force_sync, **cbs)
    ott_res = ryze_api.api_get_ott_services(sim, **cbs) if sim else {}

    categories = {}
    if isinstance(prod_res, dict) and prod_res.get("status") == "success" and isinstance(prod_res.get("data"), dict):
        raw_data = prod_res["data"]
        for cat in ("internet", "bundle", "add_ons", "entertainment", "sms", "roaming", "loyalty", "others"):
            items = raw_data.get(cat)
            if isinstance(items, list) and items:
                categories[cat] = items

    quick_coin_packs = [
        {
            "id": int(pid),
            "product_code": code,
            "price": price,
            "size": size,
            "validity": validity,
            "name": f"{size} Data Pack ({validity})",
        }
        for pid, code, price, size, validity in ryze_api.COIN_PACK_CATALOG
    ]

    ott_items = []
    if isinstance(ott_res, dict) and ott_res.get("status") == "success":
        d = ott_res.get("data")
        if isinstance(d, list):
            ott_items = d
        elif isinstance(d, dict):
            ott_items = d.get("services") or d.get("ott_services") or []

    return jsonify(
        {
            "ok": True,
            "categories": categories,
            "quick_coin_packs": quick_coin_packs,
            "ott_services": ott_items,
            "raw_status": prod_res.get("status") if isinstance(prod_res, dict) else "error",
        }
    )


@web_bp.route("/api/purchase/coin", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_purchase_coin():
    data = request.get_json(silent=True) or {}
    sim = _resolve_sim(data.get("msisdn"), require_active=True)
    if not sim:
        return jsonify({"ok": False, "error": "Active SIM not found"}), 404

    pack_id = data.get("id")
    product_code = data.get("product_code")
    price = data.get("price")
    if pack_id is None or not product_code or price is None:
        return jsonify({"ok": False, "error": "Missing id, product_code, or price"}), 400

    res = ryze_api.api_buy_with_coin(sim, pack_id, product_code, price, **_api_callbacks())
    if ryze_api.is_auth_error(res):
        return jsonify({"ok": False, "error": "Session expired"}), 401
    if isinstance(res, dict) and res.get("status") == "success":
        l_res = ryze_api.api_get_loyalty_profile(sim, **_api_callbacks())
        if l_res.get("status") == "success" and isinstance(l_res.get("data"), dict):
            _sync_sim_coins(sim.get("user_id"), sim.get("msisdn"), l_res["data"].get("available_point"))
        return jsonify({"ok": True, "message": ryze_api.extract_api_message(res, "Package activated with coins!"), "response": res})
    return jsonify({"ok": False, "error": ryze_api.extract_api_message(res, "Coin purchase failed"), "response": res}), 400


@web_bp.route("/api/purchase/balance", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_purchase_balance():
    data = request.get_json(silent=True) or {}
    sim = _resolve_sim(data.get("msisdn"), require_active=True)
    if not sim:
        return jsonify({"ok": False, "error": "Active SIM not found"}), 404

    pack_id = data.get("id")
    product_code = data.get("product_code")
    price = data.get("price")
    if pack_id is None or not product_code or price is None:
        return jsonify({"ok": False, "error": "Missing id, product_code, or price"}), 400

    res = ryze_api.api_buy_with_balance(
        sim,
        pack_id=pack_id,
        product_code=product_code,
        price_raw=price,
        product_owner=data.get("product_owner") or "CORE",
        is_auto_renew=bool(data.get("is_auto_renew", False)),
        recharge_product_code=data.get("recharge_product_code"),
        payment_product_code=data.get("payment_product_code"),
        **_api_callbacks(),
    )
    if ryze_api.is_auth_error(res):
        return jsonify({"ok": False, "error": "Session expired"}), 401
    if isinstance(res, dict) and res.get("status") == "success":
        return jsonify({"ok": True, "message": ryze_api.extract_api_message(res, "Package purchased with main balance!"), "response": res})
    return jsonify({"ok": False, "error": ryze_api.extract_api_message(res, "Balance purchase failed"), "response": res}), 400


@web_bp.route("/api/claim/daily", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_claim_daily():
    data = request.get_json(silent=True) or {}
    sim = _resolve_sim(data.get("msisdn"), require_active=True)
    if not sim:
        return jsonify({"ok": False, "error": "Active SIM not found"}), 404

    rec = _get_daily_claim_record(sim.get("msisdn"))
    if rec:
        return jsonify(
            {
                "ok": True,
                "already_claimed": True,
                "record": rec,
                "message": f"Already claimed today ({rec.get('claimed_at')}).",
            }
        )

    cbs = _api_callbacks()
    check_l = ryze_api.api_get_loyalty_profile(sim, **cbs)
    if ryze_api.is_auth_error(check_l):
        return jsonify({"ok": False, "error": "Session expired"}), 401

    coins_before = None
    if isinstance(check_l, dict) and check_l.get("status") == "success" and isinstance(check_l.get("data"), dict):
        raw_b = check_l["data"].get("available_point")
        if raw_b is not None:
            coins_before = ryze_api.safe_int(raw_b, None)

    logs, gained, coins_now, auth_failed = ryze_api.process_full_coin_claim_detailed(
        sim,
        coins_before=coins_before,
        **cbs,
    )
    if auth_failed:
        _invalidate_expired_session(sim, status="expired")
        return jsonify({"ok": False, "error": "Session expired during claim"}), 401

    now_bst = datetime.now(BST).strftime("%I:%M %p")
    streak_days, total_claimed = _update_user_streak(
        sim["user_id"],
        gained,
        msisdn=sim.get("msisdn"),
        current_coins=coins_now,
        last_auto_claim=f"WebUI ({now_bst})",
    )
    _mark_msisdn_claimed_today(sim.get("msisdn"), coins_gained=gained, last_balance=coins_now)
    return jsonify(
        {
            "ok": True,
            "already_claimed": False,
            "gained": gained,
            "current_coins": coins_now,
            "streak_days": streak_days,
            "total_claimed": total_claimed,
            "logs": logs,
        }
    )


@web_bp.route("/api/claim/free-data", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_claim_free_data():
    data = request.get_json(silent=True) or {}
    sim = _resolve_sim(data.get("msisdn"), require_active=True)
    if not sim:
        return jsonify({"ok": False, "error": "Active SIM not found"}), 404
    res = ryze_api.api_claim_free_data(sim, **_api_callbacks())
    if ryze_api.is_auth_error(res):
        return jsonify({"ok": False, "error": "Session expired"}), 401
    ok = isinstance(res, dict) and res.get("status") == "success"
    return jsonify(
        {
            "ok": ok,
            "message": ryze_api.extract_api_message(res, "Free data disbursement requested."),
            "response": res,
        }
    ), (200 if ok else 400)


# ================= HISTORY & REWARDS EXTRAS =================

@web_bp.route("/api/history/<kind>")
@require_auth(api_mode=True)
def api_history(kind):
    allowed = {"calls", "internet", "sms", "recharges", "loyalty-points"}
    if kind not in allowed:
        return jsonify({"ok": False, "error": f"Unsupported history kind: {kind}"}), 400

    sim = _resolve_sim(request.args.get("msisdn"), require_active=True)
    if not sim:
        return jsonify({"ok": False, "error": "Active SIM not found"}), 404

    res = ryze_api.api_get_usage_history(
        sim,
        kind,
        date_from=request.args.get("from"),
        date_to=request.args.get("to"),
        month=request.args.get("month"),
        year=request.args.get("year"),
        force_sync=request.args.get("force_sync") in ("1", "true"),
        **_api_callbacks(),
    )
    if ryze_api.is_auth_error(res):
        return jsonify({"ok": False, "error": "Session expired"}), 401

    items = []
    if isinstance(res, dict) and res.get("status") == "success":
        d = res.get("data")
        if isinstance(d, list):
            items = d
        elif isinstance(d, dict):
            for key in ("history", "items", "records", "transactions", "calls", "internet", "sms", "recharges", "points"):
                if isinstance(d.get(key), list):
                    items = d[key]
                    break
            if not items:
                for val in d.values():
                    if isinstance(val, list):
                        items = val
                        break
    return jsonify({"ok": True, "kind": kind, "items": items, "raw": res})


@web_bp.route("/api/rewards/extras")
@require_auth(api_mode=True)
def api_rewards_extras():
    sim = _resolve_sim(request.args.get("msisdn"), require_active=True)
    if not sim:
        return jsonify({"ok": False, "error": "Active SIM not found"}), 404

    cbs = _api_callbacks()
    my_coupons = ryze_api.api_get_my_coupons(sim, **cbs)
    all_coupons = ryze_api.api_get_all_coupons(sim, **cbs)
    partner_rewards = ryze_api.api_get_partner_rewards(sim, **cbs)
    subs = ryze_api.api_get_subscriptions(sim, **cbs)
    rne_camp = ryze_api.api_get_targeted_campaigns(sim, modality="refer-and-earn", **cbs)
    rne_invites = ryze_api.api_get_refer_invites(sim, **cbs)
    rne_claims = ryze_api.api_get_refer_claims(sim, **cbs)

    return jsonify(
        {
            "ok": True,
            "my_coupons": (my_coupons or {}).get("data") if isinstance(my_coupons, dict) else {},
            "all_coupons": (all_coupons or {}).get("data") if isinstance(all_coupons, dict) else {},
            "partner_rewards": (partner_rewards or {}).get("data") if isinstance(partner_rewards, dict) else {},
            "subscriptions": (subs or {}).get("data") if isinstance(subs, dict) else {},
            "refer_and_earn": {
                "campaign": (rne_camp or {}).get("data") if isinstance(rne_camp, dict) else {},
                "invites": (rne_invites or {}).get("data") if isinstance(rne_invites, dict) else {},
                "claims": (rne_claims or {}).get("data") if isinstance(rne_claims, dict) else {},
            },
        }
    )


# ================= ADMIN FLEET & SETTINGS =================

def _run_fleet_claim_all(trigger_label="Fleet WebUI"):
    rows = [r for r in _get_all_sims_raw() if r.get("access_token") and r.get("session_status") == "active"]
    results = []
    total_gained = 0
    claimed_count = 0
    skipped_count = 0
    failed_count = 0

    cbs = _api_callbacks()
    now_bst = datetime.now(BST).strftime("%I:%M %p")

    for sim in rows:
        msisdn = sim.get("msisdn")
        local_num = ryze_api.format_local_msisdn(msisdn)
        rec = _get_daily_claim_record(msisdn)
        if rec:
            skipped_count += 1
            results.append({"msisdn": local_num, "status": "skipped", "gained": 0, "message": "Already claimed today"})
            continue

        check_l = ryze_api.api_get_loyalty_profile(sim, **cbs)
        if ryze_api.is_auth_error(check_l):
            _invalidate_expired_session(sim, status="expired")
            failed_count += 1
            results.append({"msisdn": local_num, "status": "expired", "gained": 0, "message": "Session expired"})
            continue

        coins_before = None
        if isinstance(check_l, dict) and check_l.get("status") == "success" and isinstance(check_l.get("data"), dict):
            raw_b = check_l["data"].get("available_point")
            if raw_b is not None:
                coins_before = ryze_api.safe_int(raw_b, None)

        logs, gained, coins_now, auth_failed = ryze_api.process_full_coin_claim_detailed(sim, coins_before=coins_before, **cbs)
        if auth_failed:
            _invalidate_expired_session(sim, status="expired")
            failed_count += 1
            results.append({"msisdn": local_num, "status": "expired", "gained": 0, "message": "Session expired"})
            continue

        _update_user_streak(
            sim["user_id"],
            gained,
            msisdn=msisdn,
            current_coins=coins_now,
            last_auto_claim=f"{trigger_label} ({now_bst})",
        )
        _mark_msisdn_claimed_today(msisdn, coins_gained=gained, last_balance=coins_now)
        claimed_count += 1
        total_gained += gained
        results.append(
            {
                "msisdn": local_num,
                "status": "claimed",
                "gained": gained,
                "coins_now": coins_now,
                "logs": logs,
            }
        )
        time.sleep(0.5)

    return {
        "summary": {
            "total": len(rows),
            "claimed": claimed_count,
            "skipped": skipped_count,
            "failed": failed_count,
            "total_gained": total_gained,
        },
        "results": results,
    }


@web_bp.route("/api/admin/claim-all", methods=["POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_admin_claim_all():
    report = _run_fleet_claim_all(trigger_label="Fleet WebUI")
    return jsonify({"ok": True, **report})


@web_bp.route("/api/admin/settings", methods=["GET", "POST"])
@require_auth(api_mode=True, check_csrf=True)
def api_admin_settings():
    if request.method == "GET":
        return jsonify(
            {
                "ok": True,
                "settings": {
                    "auto_claim_enabled": _get_setting("auto_claim_enabled", "0"),
                    "auto_claim_time": _format_schedule_time_12h(_get_setting("auto_claim_time", "12:05")),
                    "auto_claim_time_24h": _parse_schedule_time_24h(_get_setting("auto_claim_time", "12:05")) or "12:05",
                    "max_sim_limit": _get_setting("max_sim_limit", "4"),
                },
            }
        )

    data = request.get_json(silent=True) or {}
    if "auto_claim_enabled" in data:
        val = "1" if str(data["auto_claim_enabled"]).lower() in ("1", "true", "yes", "on") else "0"
        _set_setting("auto_claim_enabled", val)
    if "auto_claim_time" in data:
        parsed_24 = _parse_schedule_time_24h(data["auto_claim_time"])
        if parsed_24:
            _set_setting("auto_claim_time", parsed_24)
    if "max_sim_limit" in data:
        try:
            lim = max(0, min(50, int(data["max_sim_limit"])))
            _set_setting("max_sim_limit", str(lim))
        except Exception:
            pass

    return jsonify({"ok": True, "message": "Settings updated."})


@web_bp.route("/api/admin/export")
@require_auth(api_mode=True)
def api_admin_export():
    _ensure_db()
    include_tokens = request.args.get("include_tokens") == "1"
    with _db_lock:
        all_users = list(_users_col.find({}, {"_id": 0}))
        all_sims = list(_sim_accounts_col.find({}, {"_id": 0}))
        all_settings = {
            doc["key"]: doc.get("value")
            for doc in _bot_settings_col.find({}, {"_id": 0, "key": 1, "value": 1})
            if "key" in doc
        }

    if not include_tokens:
        for row in all_users + all_sims:
            for k in ("access_token", "refresh_token", "otp_token"):
                if row.get(k):
                    row[k] = "***REDACTED***"

    payload = {
        "exported_at": datetime.now(BST).strftime("%Y-%m-%d %I:%M:%S %p"),
        "users": {str(u["user_id"]): u for u in all_users if "user_id" in u},
        "sim_accounts": all_sims,
        "settings": all_settings,
    }
    raw = json.dumps(payload, indent=2, ensure_ascii=False, default=str)
    return Response(
        raw,
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=ryze_mongodb_export.json"},
    )


# ================= BACKGROUND DAEMONS =================

def background_autoclaim_daemon():
    time.sleep(20)
    last_executed_key = ""
    try:
        last_executed_key = _get_setting("last_fleet_autoclaim_run", "")
    except Exception:
        pass

    while True:
        try:
            enabled = _get_setting("auto_claim_enabled", "0")
            if enabled == "1":
                now_bst = datetime.now(BST)
                cur_time_str = now_bst.strftime("%H:%M")
                cur_date_str = now_bst.strftime("%Y-%m-%d")
                scheduled_raw = _get_setting("auto_claim_time", "12:05")
                scheduled_24 = _parse_schedule_time_24h(scheduled_raw) or "12:05"
                scheduled_12 = _format_schedule_time_12h(scheduled_24)
                run_key = f"{cur_date_str} {scheduled_24}"
                if cur_time_str == scheduled_24 and last_executed_key != run_key:
                    last_executed_key = run_key
                    _set_setting("last_fleet_autoclaim_run", run_key)
                    print(f"[AutoClaim] Running scheduled {scheduled_12} fleet claim...")
                    res = _run_fleet_claim_all(trigger_label=f"Auto-Claim ({scheduled_12})")
                    print(f"[AutoClaim] Finished: {res['summary']}")
        except Exception as e:
            print("[AutoClaim] Scheduler error:", e)
        time.sleep(25)


def ryze_session_keepalive_daemon():
    time.sleep(30)
    print("[KeepAlive] Proactive Ryze session refresh daemon started (every 2h).")
    cbs = _api_callbacks()
    while True:
        try:
            rows = [r for r in _get_all_sims_raw() if r.get("access_token") and r.get("session_status") == "active"]
            for sim in rows:
                msisdn = sim.get("msisdn")
                try:
                    if sim.get("refresh_token"):
                        ref_res = ryze_api.api_refresh_token(sim, persist=True, on_refresh=cbs["on_refresh"])
                        if ryze_api.is_auth_error(ref_res):
                            _invalidate_expired_session(sim, status="expired")
                            continue
                    l_res = ryze_api.api_get_loyalty_profile(sim, **cbs)
                    if ryze_api.is_auth_error(l_res):
                        _invalidate_expired_session(sim, status="expired")
                    elif isinstance(l_res, dict) and l_res.get("status") == "success" and isinstance(l_res.get("data"), dict):
                        pts = l_res["data"].get("available_point")
                        if pts is not None:
                            _sync_sim_coins(sim.get("user_id"), msisdn, pts)
                    time.sleep(2)
                except Exception as e:
                    print(f"[KeepAlive] Error refreshing {msisdn}:", e)
        except Exception as e:
            print("[KeepAlive] Daemon error:", e)
        time.sleep(2 * 3600)


def keep_alive_worker():
    import requests

    time.sleep(30)
    while True:
        target_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
        if not target_url and os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip():
            target_url = f"https://{os.environ['RENDER_EXTERNAL_HOSTNAME'].strip()}"
        if target_url:
            try:
                requests.get(f"{target_url.rstrip('/')}/health", timeout=12)
            except Exception:
                pass
        time.sleep(480)


def start_background_daemons():
    global _daemons_started
    with _daemons_lock:
        if _daemons_started:
            return
        _daemons_started = True
    threading.Thread(target=background_autoclaim_daemon, daemon=True).start()
    threading.Thread(target=ryze_session_keepalive_daemon, daemon=True).start()
    if os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("RENDER_EXTERNAL_HOSTNAME"):
        threading.Thread(target=keep_alive_worker, daemon=True).start()


# ================= STANDALONE APP FACTORY =================

def create_app(start_daemons=False):
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.secret_key = get_flask_secret_key()
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    @app.route("/health")
    def health():
        return "OK", 200

    app.register_blueprint(web_bp)
    if os.environ.get("MONGODB_URI", "").strip():
        try:
            init_standalone_db()
        except Exception as e:
            print(f"[WebUI] MongoDB startup warning: {e}")
    _get_web_credentials()
    if start_daemons and os.environ.get("MONGODB_URI", "").strip():
        start_background_daemons()
    return app


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    standalone_app = create_app(start_daemons=True)
    print(f"[*] Starting Ryze Web Management App on http://0.0.0.0:{port}")
    standalone_app.run(host="0.0.0.0", port=port)
