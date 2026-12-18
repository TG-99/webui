#!/usr/bin/env python3
"""Shared Ryze (Banglalink) & OnMobile Gamize API client.

Covers authentication, live balance/active packs, product catalog,
coin/balance purchases, loyalty, coupons, usage history, roaming,
refer-and-earn, and daily gamification claims.
"""

import os
import threading
import uuid
from datetime import datetime, timezone, timedelta
import requests

BST = timezone(timedelta(hours=6))

BASE_URL = "https://ryzeapi.ryze.live"
GAMIZE_BASE_URL = "https://api.gamize.com"
DEFAULT_GAMIZE_API_KEY = "JpNaECzAU8kM454GEyVd"

COIN_PACK_CATALOG = [
    ("103", "COINRYZEMB_103", 339000.0, "100 MB", "7 Days"),
    ("102", "COINRYZE1GB_102", 839000.0, "1 GB", "3 Days"),
    ("105", "COINRYZE2GB_105", 1182000.0, "2 GB", "3 Days"),
    ("106", "COINRYZE5GB_106", 1524000.0, "5 GB", "3 Days"),
]
COIN_PACK_MAP = {
    pid: (code, price, f"{size} ({int(price):,} Coins - {validity})")
    for pid, code, price, size, validity in COIN_PACK_CATALOG
}

_otp_proxy_lock = threading.Lock()
_otp_proxy_idx = 0


def get_gamize_api_key():
    return os.environ.get("GAMIZE_API_KEY", DEFAULT_GAMIZE_API_KEY).strip() or DEFAULT_GAMIZE_API_KEY


def normalize_msisdn(msisdn):
    """Normalizes a Bangladeshi phone number to 8801XXXXXXXXX format."""
    if not msisdn:
        return ""
    clean = "".join(filter(str.isdigit, str(msisdn)))
    if clean.startswith("880"):
        return clean
    if clean.startswith("01"):
        return f"88{clean}"
    if clean.startswith("1") and len(clean) == 10:
        return f"880{clean}"
    return clean


def format_local_msisdn(msisdn):
    """Formats an MSISDN to local 01XXXXXXXXX display format when possible."""
    if not msisdn:
        return "N/A"
    clean = "".join(filter(str.isdigit, str(msisdn)))
    if clean.startswith("880") and len(clean) >= 13:
        return f"0{clean[3:]}"
    if clean.startswith("01"):
        return clean
    if len(clean) == 10 and clean.startswith("1"):
        return f"0{clean}"
    return str(msisdn)


def safe_int(val, default=0):
    if val is None:
        return default
    try:
        return int(float(val))
    except Exception:
        return default


def safe_float(val, default=0.0):
    if val is None:
        return default
    try:
        return float(val)
    except Exception:
        return default


def get_otp_proxies():
    env_list = os.environ.get("OTP_PROXIES", "").strip()
    if env_list:
        return [p.strip() for p in env_list.split(",") if p.strip()]
    single = os.environ.get("OTP_PROXY_URL", "").strip()
    if single:
        return [single]
    return []


def parse_json_with_status(response):
    try:
        res = response.json()
        if isinstance(res, dict):
            if "status_code" not in res:
                res["status_code"] = response.status_code
            return res
        return {"status_code": response.status_code, "data": res}
    except Exception:
        return {"status_code": response.status_code, "text": response.text}


def post_otp_with_proxy(url, payload, headers, timeout=12):
    global _otp_proxy_idx
    proxy_pool = get_otp_proxies()
    if not proxy_pool:
        try:
            r = requests.post(url, json=payload, headers=headers, timeout=timeout)
            return parse_json_with_status(r)
        except Exception as e:
            return {"status": "error", "message": str(e)}

    with _otp_proxy_lock:
        start = _otp_proxy_idx % len(proxy_pool)
        _otp_proxy_idx += 1

    ordered = proxy_pool[start:] + proxy_pool[:start]
    last_err = None
    for proxy_url in ordered[:6]:
        proxies = {"http": proxy_url, "https": proxy_url}
        try:
            r = requests.post(url, json=payload, headers=headers, proxies=proxies, timeout=5)
            res = parse_json_with_status(r)
            if r.status_code in (403, 429) and "status" not in res:
                last_err = f"HTTP {r.status_code} via {proxy_url}"
                continue
            return res
        except Exception as e:
            last_err = str(e)
            continue

    try:
        r = requests.post(url, json=payload, headers=headers, timeout=10)
        return parse_json_with_status(r)
    except Exception as e:
        return {"status": "error", "message": last_err or str(e)}


def get_ryze_headers(user=None, force_sync=False):
    device_id = user["device_id"] if user and user.get("device_id") else str(uuid.uuid4())
    headers = {
        "User-Agent": "Ryze-release/android/2.20.0",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Accept-Language": "en",
        "X-Platform-Name": "android",
        "X-Version-Code": "220000",
        "X-Country-Code": "88",
        "X-Device-Id": device_id,
    }
    if user and user.get("access_token"):
        headers["Authorization"] = f"Bearer {user['access_token']}"
    if user and user.get("msisdn"):
        full_msisdn = normalize_msisdn(user["msisdn"])
        headers["X-Msisdn"] = full_msisdn
        headers["X-user-id"] = full_msisdn
    if force_sync:
        headers["force-sync"] = "true"
    return headers


def is_auth_error(res):
    if not isinstance(res, dict):
        return False
    if res.get("status_code") in (401, 403):
        return True
    err = res.get("error")
    if isinstance(err, dict):
        err_code = str(err.get("code", "")).upper()
        if err_code in ("AUTH_1001", "AUTH_1002", "AUTH_1003", "AUTH_1004", "UNAUTHORIZED", "TOKEN_EXPIRED", "INVALID_TOKEN"):
            return True
    code_val = str(res.get("code", "")).upper()
    if code_val in ("401", "403", "AUTH_1001", "AUTH_1002", "AUTH_1003", "AUTH_1004", "UNAUTHORIZED"):
        return True
    if res.get("status") in ("failed", "error", "fail") or res.get("success") is False:
        msg = (str(res.get("message", "")) + " " + str(err or "")).lower()
        auth_keywords = (
            "token invalid", "invalid token", "unauthorized", "unauthenticated",
            "expired", "auth_1001", "auth_1002", "auth_1003", "auth_1004",
            "logged out", "session not found", "invalid session",
            "invalid refresh", "token not found", "revoked", "jwt",
        )
        if any(kw in msg for kw in auth_keywords):
            return True
    return False


def extract_api_message(res, default="No response received."):
    if not isinstance(res, dict):
        return default
    if res.get("message"):
        return str(res["message"])
    err = res.get("error")
    if isinstance(err, dict):
        desc = err.get("description") or err.get("message")
        if desc:
            return str(desc)
    elif err:
        return str(err)
    if res.get("text"):
        return str(res["text"])[:200]
    if res.get("status_code"):
        return f"HTTP {res['status_code']}"
    return default


def api_send_otp(user, msisdn):
    url = f"{BASE_URL}/api/v1/auth/send-otp"
    full_msisdn = normalize_msisdn(msisdn)
    payload = {"msisdn": full_msisdn, "country_code": "88"}
    headers = get_ryze_headers(user)
    headers.pop("Authorization", None)
    headers["X-Country-Code"] = "88"
    headers["X-Msisdn"] = full_msisdn
    headers["X-user-id"] = full_msisdn
    return post_otp_with_proxy(url, payload, headers, timeout=12)


def api_login_otp(user, otp, otp_token=None):
    url = f"{BASE_URL}/api/v1/auth/otp-login"
    full_msisdn = normalize_msisdn(user["msisdn"])
    tok = otp_token if otp_token is not None else user.get("otp_token", "")
    payload = {
        "msisdn": full_msisdn,
        "country_code": "88",
        "otp": str(otp).strip(),
        "otp_token": tok,
    }
    headers = get_ryze_headers(user)
    headers.pop("Authorization", None)
    headers["X-Country-Code"] = "88"
    headers["X-Msisdn"] = full_msisdn
    headers["X-user-id"] = full_msisdn
    return post_otp_with_proxy(url, payload, headers, timeout=12)


def api_refresh_token(user, persist=True, on_refresh=None):
    refresh_tok = user.get("refresh_token") if user else None
    if not refresh_tok:
        return {"status": "failed", "status_code": 401, "message": "No refresh token available"}
    url = f"{BASE_URL}/api/v1/auth/token/refresh"
    headers = get_ryze_headers(user)
    headers.pop("Authorization", None)
    payload = {
        "msisdn": normalize_msisdn(user.get("msisdn")),
        "refreshToken": refresh_tok,
        "refresh_token": refresh_tok,
        "isLogoutFromAll": False,
    }
    try:
        r = requests.post(url, json=payload, headers=headers, timeout=12)
        res = parse_json_with_status(r)

        if is_auth_error(res) or r.status_code in (401, 403):
            headers_fb = dict(headers)
            headers_fb["Authorization"] = f"Bearer {refresh_tok}"
            try:
                r_fb = requests.post(url, json=payload, headers=headers_fb, timeout=12)
                res_fb = parse_json_with_status(r_fb)
                if (
                    res_fb.get("status") == "success"
                    and isinstance(res_fb.get("data"), dict)
                    and res_fb["data"].get("access_token")
                ):
                    res = res_fb
            except Exception:
                pass

        if res.get("status") == "success" and isinstance(res.get("data"), dict):
            d = res["data"]
            new_acc = d.get("access_token")
            if not new_acc:
                return {"status": "failed", "message": "Missing access_token in refresh response"}
            new_ref = d.get("refresh_token") or refresh_tok
            new_exp = d.get("expires_at")
            user["access_token"] = new_acc
            user["refresh_token"] = new_ref
            user["expires_at"] = new_exp
            if persist and on_refresh:
                on_refresh(user, new_acc, new_ref, new_exp)
        return res
    except Exception as e:
        return {"status": "error", "message": str(e)}


def ryze_request(
    user,
    method,
    path_or_url,
    params=None,
    json_data=None,
    headers_extra=None,
    force_sync=False,
    timeout=12,
    on_refresh=None,
    on_expired=None,
):
    """Executes an authenticated Ryze request with automatic rolling token refresh."""
    if user is not None and not user.get("access_token"):
        return {"status": "failed", "status_code": 401, "message": "Not logged in"}

    url = path_or_url if path_or_url.startswith("http") else f"{BASE_URL}/{path_or_url.lstrip('/')}"
    headers = get_ryze_headers(user, force_sync=force_sync) if user else get_ryze_headers(None, force_sync=force_sync)
    if headers_extra:
        headers.update(headers_extra)

    def _send(req_headers):
        m = method.upper()
        if m == "GET":
            return requests.get(url, headers=req_headers, params=params, timeout=timeout)
        if m == "DELETE":
            return requests.delete(url, headers=req_headers, params=params, json=json_data, timeout=timeout)
        if m == "PUT":
            return requests.put(url, headers=req_headers, params=params, json=json_data or {}, timeout=timeout)
        return requests.post(url, headers=req_headers, params=params, json=json_data or {}, timeout=timeout)

    try:
        r = _send(headers)
        res = parse_json_with_status(r)

        if is_auth_error(res) and user:
            ref = api_refresh_token(user, persist=True, on_refresh=on_refresh) if user.get("refresh_token") else None
            if ref and ref.get("status") == "success" and user.get("access_token"):
                headers = get_ryze_headers(user, force_sync=force_sync)
                if headers_extra:
                    headers.update(headers_extra)
                r2 = _send(headers)
                retry_res = parse_json_with_status(r2)
                if is_auth_error(retry_res) and on_expired:
                    on_expired(user)
                return retry_res
            if (not user.get("refresh_token") or (ref and is_auth_error(ref))) and on_expired:
                on_expired(user)
        return res
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ================= PROFILE & BALANCE APIS =================

def api_get_me(user, force_sync=False, **callbacks):
    return ryze_request(user, "GET", "/api/v1/me", force_sync=force_sync, **callbacks)


def api_get_balance(user, balance_type=None, force_sync=False, **callbacks):
    params = {"type": balance_type} if balance_type else None
    return ryze_request(
        user,
        "GET",
        "/api/v1/balance",
        params=params,
        headers_extra={"Cache-Control": "no-cache"},
        force_sync=force_sync,
        **callbacks,
    )


def api_logout(user, **callbacks):
    if not user or not user.get("msisdn"):
        return {"status": "failed", "message": "Missing MSISDN"}
    payload = {"msisdn": normalize_msisdn(user["msisdn"])}
    return ryze_request(user, "POST", "/api/v1/auth/logout", json_data=payload, **callbacks)


# ================= PRODUCTS & PURCHASES =================

def api_get_products(user=None, force_sync=False, **callbacks):
    return ryze_request(user, "GET", "/api/v1/products", force_sync=force_sync, **callbacks)


def api_get_ott_services(user=None, **callbacks):
    return ryze_request(user, "GET", "/api/v1/products/ott-services", **callbacks)


def api_buy_with_coin(user, pack_id, product_code, price_raw, **callbacks):
    payload = {
        "msisdn": normalize_msisdn(user["msisdn"]),
        "total_amount": float(price_raw),
        "order_info": [
            {
                "id": int(pack_id),
                "product_owner": "LOYALTY",
                "product_code": product_code,
                "price": float(price_raw),
                "is_auto_renew": False,
            }
        ],
    }
    return ryze_request(user, "POST", "/api/v1/purchase-with-coin", json_data=payload, **callbacks)


def api_buy_with_balance(
    user,
    pack_id,
    product_code,
    price_raw,
    product_owner="CORE",
    is_auto_renew=False,
    recharge_product_code=None,
    payment_product_code=None,
    **callbacks,
):
    order_item = {
        "id": int(pack_id),
        "product_owner": product_owner or "CORE",
        "product_code": product_code,
        "price": float(price_raw),
        "is_auto_renew": bool(is_auto_renew),
    }
    if recharge_product_code:
        order_item["recharge_product_code"] = recharge_product_code
    if payment_product_code:
        order_item["payment_product_code"] = payment_product_code

    payload = {
        "msisdn": normalize_msisdn(user["msisdn"]),
        "total_amount": float(price_raw),
        "order_info": [order_item],
    }
    return ryze_request(user, "POST", "/api/v1/purchase-with-balance", json_data=payload, **callbacks)


def api_claim_free_data(user, **callbacks):
    return ryze_request(user, "POST", "/api/v1/disbursement/free-data", json_data={}, **callbacks)


# ================= LOYALTY, COUPONS & GAMIFICATION =================

def api_get_loyalty_profile(user, **callbacks):
    return ryze_request(
        user,
        "GET",
        "/api/v1/loyalty/profile",
        headers_extra={"Cache-Control": "no-cache"},
        **callbacks,
    )


def api_get_partner_rewards(user, force_sync=False, **callbacks):
    return ryze_request(user, "GET", "/api/v1/loyalty/partners/rewards", force_sync=force_sync, **callbacks)


def api_get_my_coupons(user, force_sync=False, **callbacks):
    return ryze_request(user, "GET", "/api/v1/coupons/my-coupons", force_sync=force_sync, **callbacks)


def api_get_all_coupons(user, force_sync=False, **callbacks):
    return ryze_request(user, "GET", "/api/v1/coupons/all-coupons", force_sync=force_sync, **callbacks)


def api_get_partner_token(user, partner="onmobile-gamification", **callbacks):
    return ryze_request(user, "GET", f"/api/v1/tps/partner-tokens/{partner}", **callbacks)


def api_get_gamification_components(user, **callbacks):
    return ryze_request(user, "GET", "/api/v1/components/gamification", **callbacks)


def api_get_daily_checkin_gamification(user, **callbacks):
    return ryze_request(user, "GET", "/api/v1/campaigns/daily-checkin-gamification", **callbacks)


def api_get_targeted_campaigns(user, modality="refer-and-earn", force_sync=False, **callbacks):
    return ryze_request(
        user,
        "GET",
        f"/api/v1/campaigns/targeted-campaigns/modality/{modality}",
        force_sync=force_sync,
        **callbacks,
    )


def api_claim_targeted_campaign_reward(
    user,
    campaign_code,
    reward_code,
    product_code=None,
    product_id=None,
    slab_id=None,
    modality=None,
    **callbacks,
):
    path = "/api/v1/campaigns/targeted-campaigns/reward/claim"
    if modality:
        path += f"?modality={modality}"
    payload = {
        "campaign_code": campaign_code,
        "reward_code": reward_code,
        "msisdn": normalize_msisdn(user["msisdn"]),
        "product_code": product_code,
        "product_id": product_id,
        "slab_id": slab_id,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    return ryze_request(user, "POST", path, json_data=payload, **callbacks)


def call_gamize_api(endpoint, method="GET", partner_token="", params=None, json_data=None):
    url = f"{GAMIZE_BASE_URL}{endpoint}"
    headers = {
        "User-Agent": "okhttp/4.12.0",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Gamification-API-Key": get_gamize_api_key(),
        "X-Gamification-Identifier-Key": str(partner_token),
        "referer": "",
    }
    try:
        if method.upper() == "GET":
            r = requests.get(url, headers=headers, params=params, timeout=12)
        else:
            r = requests.post(url, headers=headers, params=params, json=json_data or {}, timeout=12)
        try:
            return r.json()
        except Exception:
            return {"status_code": r.status_code, "text": r.text}
    except Exception as e:
        return {"error": str(e)}


# ================= USAGE HISTORY, ROAMING & REFERRALS =================

def api_get_usage_history(user, kind, date_from=None, date_to=None, month=None, year=None, force_sync=False, **callbacks):
    """Fetches usage or transaction history: calls, internet, sms, recharges, loyalty-points."""
    kind = kind.strip().lower()
    if kind == "loyalty-points":
        now = datetime.now(BST)
        params = {
            "month": str(month or now.month),
            "year": str(year or now.year),
        }
    else:
        now = datetime.now(BST)
        default_from = (now - timedelta(days=7)).strftime("%Y-%m-%d")
        default_to = now.strftime("%Y-%m-%d")
        params = {
            "from": date_from or default_from,
            "to": date_to or default_to,
        }
    return ryze_request(
        user,
        "GET",
        f"/api/v1/usage-history/{kind}",
        params=params,
        force_sync=force_sync,
        **callbacks,
    )


def api_get_roaming_status(user, force_sync=False, **callbacks):
    return ryze_request(user, "GET", "/api/v1/roaming/status", force_sync=force_sync, **callbacks)


def api_get_subscriptions(user, force_sync=False, **callbacks):
    return ryze_request(user, "GET", "/api/v1/tps/partners/subscriptions", force_sync=force_sync, **callbacks)


def api_get_refer_invites(user, **callbacks):
    return ryze_request(user, "GET", "/api/v1/refer-and-earn/history/invites", **callbacks)


def api_get_refer_claims(user, force_sync=False, **callbacks):
    return ryze_request(user, "GET", "/api/v1/refer-and-earn/history/claims", force_sync=force_sync, **callbacks)


# ================= GAMIFICATION CLAIM ENGINE =================

def process_full_coin_claim_detailed(user, coins_before=None, **callbacks):
    """Runs Ryze daily check-in + OnMobile Gamize streak/spin-wheel + targeted campaigns."""
    logs = []
    total_coins_gained = 0
    fallback_coins = coins_before if coins_before is not None else (user.get("current_coins") or 0)

    checkin_res = api_get_daily_checkin_gamification(user, **callbacks)
    if is_auth_error(checkin_res):
        return logs, 0, fallback_coins, True
    if checkin_res.get("status") == "success" and isinstance(checkin_res.get("data"), dict):
        c_data = checkin_res["data"]
        daily_data = c_data.get("daily_checkin_gamification_data") or c_data
        cur_count = daily_data.get("current_checkin_count", 0)
        tgt_count = daily_data.get("target_checkin_count", 7)
        logs.append(f"Daily Check-in Progress: {cur_count}/{tgt_count} days")

    token_res = api_get_partner_token(user, "onmobile-gamification", **callbacks)
    if is_auth_error(token_res):
        return logs, 0, fallback_coins, True
    partner_token = None
    if token_res.get("status") == "success" and isinstance(token_res.get("data"), dict):
        partner_token = token_res["data"].get("token")

    spin_rule_names = ["Slot150K", "Jackpot15K", "Pool", "spin_wheel", "ryze_spin_wheel", "daily_spin"]
    for _r in ["Slot7", "5Star", "Slot250K", "Spin250K", "Spin150K", "Spin7", "Scratch15k", "New5Star"]:
        if _r not in spin_rule_names:
            spin_rule_names.append(_r)
    streak_rule_names = ["daily_streak", "ryze_daily_streak", "daily_checkin"]

    if checkin_res.get("status") == "success" and isinstance(checkin_res.get("data"), dict):
        c_data = checkin_res["data"]
        for k in ("daily_games_data", "gamecard_data", "game_card_data", "milestone_game_data"):
            gd = c_data.get(k)
            if gd and isinstance(gd, dict) and gd.get("rule_name"):
                r_name = gd["rule_name"]
                if r_name not in spin_rule_names:
                    spin_rule_names.append(r_name)

    comp_res = api_get_gamification_components(user, **callbacks)
    if comp_res.get("status") == "success" and isinstance(comp_res.get("data"), dict):
        components = comp_res["data"].get("components", [])
        for comp in components:
            ds = comp.get("daily_streak_gamification_data")
            if ds and isinstance(ds, dict):
                r_name = ds.get("rule_name")
                if r_name and r_name not in streak_rule_names:
                    streak_rule_names.append(r_name)
            mg = comp.get("mini_games_data")
            if mg and isinstance(mg, dict):
                for item in mg.get("items", []):
                    r_name = item.get("rule_name")
                    if r_name and r_name not in spin_rule_names:
                        spin_rule_names.append(r_name)

    if partner_token:
        for s_rule in set(streak_rule_names):
            streak_res = call_gamize_api(
                "/GamificationUserService/reward/get/daily/streak/reward",
                method="GET",
                partner_token=partner_token,
                params={"ruleName": s_rule, "rewardWon": "true", "lang": "en"},
            )
            if isinstance(streak_res, dict):
                msg = streak_res.get("message") or streak_res.get("status")
                if streak_res.get("rewardWon") or streak_res.get("isRewarded") or "success" in str(msg or "").lower():
                    coins = safe_int(
                        streak_res.get("coins") if streak_res.get("coins") is not None else streak_res.get("points"),
                        0,
                    )
                    total_coins_gained += coins
                    logs.append(f"Daily Streak ({s_rule}): Claimed (+{coins:,} Coins)")
                elif msg and str(msg).lower() != "none":
                    logs.append(f"Streak ({s_rule}): {msg}")

        for sp_rule in spin_rule_names:
            rule_reward = call_gamize_api(
                "/GamificationUserService/reward/get/rule/reward",
                method="GET",
                partner_token=partner_token,
                params={"ruleName": sp_rule, "lang": "en"},
            )
            if not isinstance(rule_reward, dict):
                continue

            w = rule_reward.get("widget") or {}
            sp = w.get("spinWheel") or w.get("games") or {}
            try:
                spins_left = int(w.get("noOfSpinsLeft") or sp.get("noOfSpinsLeft") or 0)
            except Exception:
                spins_left = 1 if w.get("display") else 0

            if not w or not w.get("display") or spins_left <= 0:
                continue

            sess_id = w.get("sessionId", "")
            template_id = str(sp.get("id") or "")
            default_rule_id = "6a5efc186c0b0300011f04a1" if "150" in sp_rule else sp_rule
            rule_id = str(sp.get("ruleId") or default_rule_id)
            offer_id = str(sp.get("offerId") or "")
            org_id = str(sp.get("orgId") or "214")
            type_code = sp.get("type", 2)
            reward_coins = safe_int(sp.get("coins"), 0)
            if reward_coins <= 0:
                continue
            reward_points = sp.get("pointsWon") or sp.get("points") or 0
            quad_res = sp.get("result", 0)
            reward_type = sp.get("rewardType", 3)
            message_text = sp.get("winingText") or "win"
            win_status = sp.get("winStatus", True)
            voucher_code = sp.get("voucher", "")

            disp_res = call_gamize_api(
                "/GamificationUserService/usertransaction/activity/displayed",
                method="POST",
                partner_token=partner_token,
                json_data={
                    "templateId": template_id,
                    "ruleId": rule_id,
                    "offerId": offer_id,
                    "type": type_code,
                    "sessionId": sess_id,
                },
            )
            activity_id = ""
            if isinstance(disp_res, dict):
                utx = disp_res.get("UserTransaction")
                utx_id = utx.get("id") if isinstance(utx, dict) else None
                activity_id = str(utx_id or disp_res.get("id") or "")
            if not activity_id:
                continue

            call_gamize_api(
                "/GamificationUserService/usertransaction/activity/played",
                method="POST",
                partner_token=partner_token,
                json_data={
                    "id": activity_id,
                    "templateId": template_id,
                    "ruleId": rule_id,
                    "offerId": offer_id,
                    "type": type_code,
                },
            )

            won_res = call_gamize_api(
                "/GamificationUserService/usertransaction/activity/rewardwon",
                method="POST",
                partner_token=partner_token,
                json_data={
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
                    "result": quad_res,
                },
            )
            if isinstance(won_res, dict):
                msg = won_res.get("message") or won_res.get("status")
                won_ok = bool(won_res.get("winStatus")) or ("success" in str(msg or "").lower())
                won_coins_raw = safe_int(won_res.get("coins"), 0)
                credited_coins = won_coins_raw if won_coins_raw > 0 else reward_coins
                if won_ok:
                    total_coins_gained += credited_coins
                    logs.append(f"Spin / Reward ({sp_rule}): {msg or 'Claimed'} (+{credited_coins:,} Coins)")
                elif msg:
                    logs.append(f"Spin / Reward ({sp_rule}): {msg}")
            elif isinstance(disp_res, dict) and disp_res.get("message"):
                logs.append(f"Spin ({sp_rule}): {disp_res.get('message')}")
    else:
        logs.append("Gamification partner session token not found.")

    for mod in ("refer-and-earn", "rne-milestone"):
        tc_res = api_get_targeted_campaigns(user, modality=mod, **callbacks)
        if tc_res.get("status") == "success" and isinstance(tc_res.get("data"), dict):
            c_list = tc_res["data"].get("campaigns", []) or tc_res["data"].get("milestones", [])
            for c in c_list:
                if (c.get("progress") or 0) >= 100:
                    c_code = c.get("campaign_code")
                    r_code = c.get("reward_code", "coin")
                    cl_res = api_claim_targeted_campaign_reward(
                        user,
                        c_code,
                        r_code,
                        product_code=c.get("product_code"),
                        product_id=c.get("product_id"),
                        slab_id=c.get("slab_id"),
                        modality=mod,
                        **callbacks,
                    )
                    if cl_res.get("status") == "success":
                        cl_data = cl_res.get("data") if isinstance(cl_res.get("data"), dict) else {}
                        camp_coins = safe_int(
                            cl_data.get("coins") if cl_data.get("coins") is not None else cl_data.get("points"),
                            0,
                        )
                        total_coins_gained += camp_coins
                        logs.append(f"Campaign ({c_code}): Reward claimed")

    l_res = api_get_loyalty_profile(user, **callbacks)
    if is_auth_error(l_res):
        return logs, total_coins_gained, fallback_coins, True

    coins_now = None
    if l_res.get("status") == "success" and isinstance(l_res.get("data"), dict):
        raw_pts = l_res["data"].get("available_point")
        if raw_pts is not None:
            coins_now = safe_int(raw_pts, None)

    if coins_now is None:
        coins_now = fallback_coins

    if coins_before is not None and coins_now > coins_before:
        observed_delta = coins_now - coins_before
        if observed_delta > total_coins_gained:
            total_coins_gained = observed_delta

    return logs, total_coins_gained, coins_now, False


# ================= NORMALIZED PARSERS =================

def extract_balance_summary(me_res, balance_res, loyalty_res):
    """Unifies /api/v1/balance (APK model), /api/v1/me, and /api/v1/loyalty/profile."""
    profile_info = {}
    package_info = {}
    bonus_info = {}
    legacy_rem = {}

    if isinstance(me_res, dict) and me_res.get("status") == "success" and isinstance(me_res.get("data"), dict):
        d = me_res["data"]
        profile_info = d.get("profile") or {}
        package_info = d.get("package_info") or {}
        bonus_info = d.get("bonus") or {}
        legacy_bal_info = d.get("balance_info") or {}
        legacy_rem = legacy_bal_info.get("remaining_balance") or {}

    bal_data = {}
    rem_bal = {}
    if isinstance(balance_res, dict) and balance_res.get("status") == "success" and isinstance(balance_res.get("data"), dict):
        bal_data = balance_res["data"]
        rem_bal = bal_data.get("balance") or bal_data.get("remaining_balance") or {}

    # Main balance (BDT)
    main_amount = safe_float(
        rem_bal.get("amount")
        if rem_bal.get("amount") is not None
        else legacy_rem.get("mobile_balance"),
        0.0,
    )
    currency = rem_bal.get("currency") or "BDT"
    expiry = (
        rem_bal.get("expiry")
        or bal_data.get("expire_date")
        or bal_data.get("expiry_date")
        or ""
    )

    # Internet / Voice / SMS remaining + totals
    rem_internet = safe_float(
        rem_bal.get("remaining_internet")
        if rem_bal.get("remaining_internet") is not None
        else legacy_rem.get("data_balance"),
        0.0,
    )
    tot_internet = safe_float(rem_bal.get("total_internet"), 0.0)
    internet_unit = rem_bal.get("internet_unit") or "MB"

    rem_minute = safe_float(
        rem_bal.get("remaining_minute")
        if rem_bal.get("remaining_minute") is not None
        else legacy_rem.get("voice_balance"),
        0.0,
    )
    tot_minute = safe_float(rem_bal.get("total_minute"), 0.0)
    minute_unit = rem_bal.get("minute_unit") or "Mins"

    rem_sms = safe_int(
        rem_bal.get("remaining_sms")
        if rem_bal.get("remaining_sms") is not None
        else legacy_rem.get("sms_balance"),
        0,
    )
    tot_sms = safe_int(rem_bal.get("total_sms"), 0)
    sms_unit = rem_bal.get("sms_unit") or "SMS"

    # Active packs breakdown
    active_packs = {
        "internet": bal_data.get("internet") or [],
        "minute": bal_data.get("minute") or [],
        "sms": bal_data.get("sms") or [],
    }

    # Loan & Roaming & Booster eligibility
    loan_info = bal_data.get("loan") or {}
    roaming_bal = bal_data.get("roaming_balance") or {}
    threshold = bal_data.get("threshold") or {}

    # Loyalty
    l_data = {}
    if isinstance(loyalty_res, dict) and loyalty_res.get("status") == "success" and isinstance(loyalty_res.get("data"), dict):
        l_data = loyalty_res["data"]

    coins = safe_int(l_data.get("available_point"), 0)
    slab = l_data.get("slab") or "Silver"

    raw_pkg_name = str(profile_info.get("package_name") or "").strip()
    pkg_name = raw_pkg_name if (raw_pkg_name and not raw_pkg_name.isdigit()) else "Ryze Prepaid"

    return {
        "profile": {
            "name": profile_info.get("name") or "",
            "email": profile_info.get("email") or "",
            "msisdn": profile_info.get("msisdn") or "",
            "picture": profile_info.get("picture") or "",
            "refer_code": profile_info.get("refer_code") or "",
            "package_name": pkg_name,
            "package_id": str(package_info.get("package_id") or ""),
            "daily_check_in_title": bonus_info.get("daily_check_in_title") or "",
        },
        "balance": {
            "amount": main_amount,
            "currency": currency,
            "expiry": expiry,
            "remaining_internet": rem_internet,
            "total_internet": tot_internet,
            "internet_unit": internet_unit,
            "remaining_minute": rem_minute,
            "total_minute": tot_minute,
            "minute_unit": minute_unit,
            "remaining_sms": rem_sms,
            "total_sms": tot_sms,
            "sms_unit": sms_unit,
            "loan_amount": safe_float(loan_info.get("amount"), 0.0),
            "roaming_balance": roaming_bal,
            "threshold": threshold,
            "is_booster_purchasable": bool(bal_data.get("is_booster_purchasable", False)),
        },
        "active_packs": active_packs,
        "loyalty": {
            "available_point": coins,
            "slab": slab,
            "expiry_date": l_data.get("expiry_date") or "",
            "points_expiring": l_data.get("points_expiring") or "",
            "enrolled_date": l_data.get("enrolled_date") or "",
        },
    }
