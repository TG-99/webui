import sys
import os
import asyncio
import datetime
import time
import math
import logging
import json
import gc
import re
from contextlib import asynccontextmanager
from typing import Dict, Any, Optional, List
from urllib.parse import urlsplit, urlunsplit
from dotenv import load_dotenv

# Ensure local directory is in python search path
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import uvicorn
import httpx
from bson import ObjectId
from pymongo import MongoClient, DESCENDING, UpdateOne
from pymongo.errors import DuplicateKeyError

# ==========================================
# 1. CONFIGURATIONS
# ==========================================
load_dotenv()
MONGO_URI = os.environ.get("MONGO_URI") or os.environ.get("MONGODB_URI", "mongodb+srv://mltb-2:mltb-2@cluster0.56sdwsb.mongodb.net")
DB_NAME = os.environ.get("MONGO_DB_NAME", "alive_manager")
PREDEFINED_URI = os.environ.get("MONGODB_PREDEFINED_URI", MONGO_URI)

DHAKA_TZ = datetime.timezone(datetime.timedelta(hours=6))

# Auto-detect BASE_URL from platform env vars if not explicitly set
def _detect_base_url():
    """Auto-detect the app's external URL from platform environment variables."""
    explicit = os.environ.get("BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")

    # Render: sets RENDER_EXTERNAL_HOSTNAME (e.g. my-app.onrender.com)
    render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
    if render_host:
        return f"https://{render_host}"

    # Render: some versions set RENDER_EXTERNAL_URL directly
    render_url = os.environ.get("RENDER_EXTERNAL_URL")
    if render_url:
        return render_url.rstrip("/")

    # Heroku: requires Dyno Metadata lab feature enabled
    heroku_app = os.environ.get("HEROKU_APP_NAME")
    if heroku_app:
        return f"https://{heroku_app}.herokuapp.com"

    # Railway
    railway_url = os.environ.get("RAILWAY_PUBLIC_DOMAIN")
    if railway_url:
        return f"https://{railway_url}"

    # Koyeb
    koyeb_url = os.environ.get("KOYEB_PUBLIC_DOMAIN")
    if koyeb_url:
        return f"https://{koyeb_url}"

    return None

BASE_URL = _detect_base_url()

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("keepalive")

# ==========================================
# 2. DATABASE LAYER
# ==========================================
client = MongoClient(
    MONGO_URI,
    serverSelectionTimeoutMS=5000,
    connectTimeoutMS=5000,
    socketTimeoutMS=10000,
    maxPoolSize=10,
    minPoolSize=1,
    maxIdleTimeMS=30000
)
db = client[DB_NAME]

def serialize_doc(doc):
    """Utility to map MongoDB ObjectId to string 'id' for API compatibility."""
    if not doc:
        return None
    doc = dict(doc)
    if "_id" in doc:
        doc["id"] = str(doc.pop("_id"))
    return doc



def init_db():
    """Initializes the database collections and unique indexes."""
    try:
        # Check connection
        client.admin.command('ping')
        logger.info("Successfully connected to MongoDB.")
        
        # Enforce unique index on url in targets collection
        db.targets.create_index("url", unique=True)
        # Create helper index for log queries
        db.ping_logs.create_index([("target_id", 1), ("timestamp", DESCENDING)])
        db.ping_logs.create_index([("timestamp", DESCENDING)])
        db.targets.create_index("active")
        db.targets.create_index("order")
        
        # Check if any target is missing 'order' field
        if db.targets.count_documents({"order": {"$exists": False}}) > 0:
            logger.info("Some targets are missing 'order' field. Re-indexing all targets...")
            all_targets = list(db.targets.find().sort("created_at", DESCENDING))
            for index, target in enumerate(all_targets):
                db.targets.update_one(
                    {"_id": target["_id"]},
                    {"$set": {"order": index + 1}}
                )
            logger.info("Re-indexing completed successfully.")
        
        logger.info("MongoDB collections and indexes initialized successfully.")
    except Exception as e:
        logger.error(f"Error initializing MongoDB database: {e}")

def _reindex_targets(prioritized_id: Optional[str] = None, desired_order: Optional[int] = None):
    """Normalize target order fields to contiguous 1..N values, optionally placing one target at desired_order."""
    targets = list(db.targets.find().sort([("order", 1), ("created_at", DESCENDING)]))
    if prioritized_id is not None and desired_order is not None:
        target_doc = next((t for t in targets if str(t["_id"]) == prioritized_id), None)
        if target_doc is not None:
            remaining = [t for t in targets if str(t["_id"]) != prioritized_id]
            insert_idx = max(0, min(desired_order - 1, len(remaining)))
            remaining.insert(insert_idx, target_doc)
            targets = remaining
    for index, doc in enumerate(targets):
        new_order = index + 1
        if doc.get("order") != new_order:
            db.targets.update_one(
                {"_id": doc["_id"]},
                {"$set": {"order": new_order}}
            )

def add_target(name: str, url: str, interval: int = 10, order: Optional[int] = None) -> str:
    """Adds a new Keep-Alive target to targets collection."""
    created_at = datetime.datetime.now(DHAKA_TZ).isoformat()
    desired_order = order
    if order is None:
        try:
            highest = db.targets.find_one(sort=[("order", DESCENDING)])
            order = (highest["order"] + 1) if (highest and "order" in highest) else 1
        except Exception:
            order = 1
    new_target = {
        "name": name.strip(),
        "url": url.strip(),
        "interval": interval,
        "active": 1,
        "created_at": created_at,
        "last_pinged_at": None,
        "status": "PENDING",
        "last_response_time": None,
        "last_status_code": None,
        "order": order
    }
    result = db.targets.insert_one(new_target)
    target_id = str(result.inserted_id)
    _reindex_targets(prioritized_id=target_id if desired_order is not None else None, desired_order=desired_order)
    return target_id

def get_all_targets():
    """Retrieves all Keep-Alive targets sorted by order."""
    targets = db.targets.find().sort([("order", 1), ("created_at", DESCENDING)])
    return [serialize_doc(t) for t in targets]

def get_target_by_id(target_id: str):
    """Retrieves a single target by its stringified ObjectId."""
    try:
        row = db.targets.find_one({"_id": ObjectId(target_id)})
        return serialize_doc(row) if row else None
    except Exception:
        return None

def toggle_target_active(target_id: str, active: int):
    """Toggles target active status."""
    try:
        db.targets.update_one(
            {"_id": ObjectId(target_id)},
            {"$set": {"active": active}}
        )
    except Exception as e:
        logger.error(f"Error toggling active status: {e}")

COOLDOWN_CYCLE_SECONDS = 8 * 3600  # 8-hour countdown after machine_cooldown ends
COOLDOWN_MAX_BODY_BYTES = 8192     # Cap body read to avoid buffering large responses into RAM
_ISO_TS_REGEX = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")

def is_instabox_url(url: str) -> bool:
    """Return True if url is an https://*instabox.tech link."""
    if not url:
        return False
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme.lower() != "https":
            return False
        host = (parsed.hostname or "").lower()
        return host == "instabox.tech" or host.endswith(".instabox.tech")
    except Exception:
        return False

def _parse_iso_dhaka(ts_str: Optional[str]) -> Optional[datetime.datetime]:
    """Parse an ISO-8601 timestamp string into a timezone-aware Dhaka datetime."""
    if not ts_str or not isinstance(ts_str, str):
        return None
    try:
        normalized = ts_str.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=DHAKA_TZ)
        return dt.astimezone(DHAKA_TZ)
    except Exception:
        return None

def parse_instabox_cooldown(raw_bytes: bytes, now: Optional[datetime.datetime] = None) -> Optional[Dict[str, Any]]:
    """
    Parse an Instabox machine_cooldown JSON error payload.
    Returns dict with retry_after_seconds, message, and cooldown_until (datetime) if matched, else None.
    """
    if not raw_bytes:
        return None
    try:
        payload = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
    except Exception:
        return None

    if not isinstance(payload, dict):
        return None
    err = payload.get("error")
    if not isinstance(err, dict) or err.get("code") != "machine_cooldown":
        return None

    now = now or datetime.datetime.now(DHAKA_TZ)
    message = str(err.get("message") or "Machine is cooling down")
    retry_seconds: Optional[int] = None

    raw_retry = err.get("retryAfterSeconds")
    if raw_retry is not None and not isinstance(raw_retry, bool):
        try:
            val = float(raw_retry)
            if math.isfinite(val) and val > 0:
                retry_seconds = int(math.ceil(val))
        except (TypeError, ValueError):
            retry_seconds = None

    cooldown_until: Optional[datetime.datetime] = None
    if retry_seconds is not None:
        cooldown_until = now + datetime.timedelta(seconds=retry_seconds)
    else:
        match = _ISO_TS_REGEX.search(message)
        if match:
            parsed_until = _parse_iso_dhaka(match.group(0))
            if parsed_until and parsed_until > now:
                cooldown_until = parsed_until
                retry_seconds = int(math.ceil((parsed_until - now).total_seconds()))

    if cooldown_until is None or retry_seconds is None or retry_seconds <= 0:
        return None

    return {
        "retry_after_seconds": retry_seconds,
        "message": message,
        "cooldown_until": cooldown_until
    }

def sync_expired_cooldown(target: Dict[str, Any], now: Optional[datetime.datetime] = None) -> bool:
    """
    If a target's machine_cooldown period has elapsed, transition it to the 8-hour next-cooldown countdown.
    Updates both MongoDB and the passed target dict. Returns True if a transition occurred.
    """
    cooldown_until = _parse_iso_dhaka(target.get("cooldown_until"))
    if not cooldown_until:
        return False

    now = now or datetime.datetime.now(DHAKA_TZ)
    if now < cooldown_until:
        return False

    next_cooldown_at = cooldown_until + datetime.timedelta(seconds=COOLDOWN_CYCLE_SECONDS)
    updates = {
        "cooldown_until": None,
        "cooldown_started_at": cooldown_until.isoformat(),
        "cooldown_duration_seconds": COOLDOWN_CYCLE_SECONDS,
        "cooldown_message": None,
        "next_cooldown_at": next_cooldown_at.isoformat(),
    }
    try:
        db.targets.update_one(
            {"_id": ObjectId(target["id"])},
            {"$set": updates}
        )
    except Exception as e:
        logger.error(f"Error transitioning expired cooldown for target {target.get('id')}: {e}")

    target.update(updates)
    return True

def update_target_details(target_id: str, name: str, url: str, interval: int, order: Optional[int] = None):
    """Updates target name, url, check interval, and order."""
    try:
        clean_url = url.strip()
        update_fields = {
            "name": name.strip(),
            "url": clean_url,
            "interval": interval
        }
        update_op: Dict[str, Any] = {"$set": update_fields}
        if not is_instabox_url(clean_url):
            update_op["$unset"] = {
                "cooldown_until": "",
                "cooldown_started_at": "",
                "cooldown_duration_seconds": "",
                "cooldown_message": "",
                "next_cooldown_at": "",
            }
        db.targets.update_one(
            {"_id": ObjectId(target_id)},
            update_op
        )
        if order is not None:
            _reindex_targets(prioritized_id=target_id, desired_order=order)
    except Exception as e:
        logger.error(f"Error updating target details: {e}")
        raise e

def delete_target(target_id: str):
    """Deletes a target and all its logs."""
    try:
        obj_id = ObjectId(target_id)
        db.targets.delete_one({"_id": obj_id})
        # Delete matching logs
        db.ping_logs.delete_many({"target_id": target_id})
        _reindex_targets()
    except Exception as e:
        logger.error(f"Error deleting target: {e}")

def get_active_targets():
    """Retrieves active Keep-Alive targets sorted by order."""
    targets = db.targets.find({"active": 1}).sort([("order", 1), ("created_at", DESCENDING)])
    return [serialize_doc(t) for t in targets]

def update_target_ping_status(
    target_id: str,
    status: str,
    response_time: int,
    status_code: int,
    cooldown_info: Optional[Dict[str, Any]] = None,
    existing_target: Optional[Dict[str, Any]] = None
):
    """Updates target metrics on pinger success/failure, including Instabox cooldown state transitions."""
    try:
        now = datetime.datetime.now(DHAKA_TZ)
        last_pinged_at = now.isoformat()
        set_fields: Dict[str, Any] = {
            "status": status,
            "last_pinged_at": last_pinged_at,
            "last_response_time": response_time,
            "last_status_code": status_code
        }

        if cooldown_info:
            new_until: datetime.datetime = cooldown_info["cooldown_until"]
            new_retry: int = cooldown_info["retry_after_seconds"]
            existing_until = _parse_iso_dhaka(existing_target.get("cooldown_until")) if existing_target else None
            same_window = (
                existing_until is not None
                and abs((new_until - existing_until).total_seconds()) <= 120
                and existing_target.get("cooldown_started_at")
                and existing_target.get("cooldown_duration_seconds")
            )
            if same_window:
                set_fields["cooldown_started_at"] = existing_target["cooldown_started_at"]
                set_fields["cooldown_duration_seconds"] = existing_target["cooldown_duration_seconds"]
            else:
                set_fields["cooldown_started_at"] = last_pinged_at
                set_fields["cooldown_duration_seconds"] = new_retry
            set_fields["cooldown_until"] = new_until.isoformat()
            set_fields["cooldown_message"] = cooldown_info["message"]
            set_fields["next_cooldown_at"] = None
        elif existing_target and existing_target.get("cooldown_until"):
            if status == "UP":
                # Machine responded normally before or at cooldown end; start the 8-hour countdown now
                next_cooldown_at = now + datetime.timedelta(seconds=COOLDOWN_CYCLE_SECONDS)
                set_fields["cooldown_until"] = None
                set_fields["cooldown_started_at"] = last_pinged_at
                set_fields["cooldown_duration_seconds"] = COOLDOWN_CYCLE_SECONDS
                set_fields["cooldown_message"] = None
                set_fields["next_cooldown_at"] = next_cooldown_at.isoformat()
            else:
                # Transient non-cooldown error during an active cooldown: leave existing timer untouched
                existing_until = _parse_iso_dhaka(existing_target.get("cooldown_until"))
                if existing_until and now < existing_until:
                    set_fields["status"] = "COOLDOWN"

        db.targets.update_one(
            {"_id": ObjectId(target_id)},
            {"$set": set_fields}
        )
        return set_fields
    except Exception as e:
        logger.error(f"Error updating target ping status: {e}")
        return {}

def insert_ping_log(target_id: str, status: str, response_time: int, status_code: int, error_message: str = None):
    """Inserts a ping response execution log entry and caps logs globally to the last 100 without loading ID arrays into RAM."""
    try:
        timestamp = datetime.datetime.now(DHAKA_TZ).isoformat()
        new_log = {
            "target_id": str(target_id),
            "timestamp": timestamp,
            "status": status,
            "response_time_ms": response_time,
            "status_code": status_code,
            "error_message": error_message
        }
        db.ping_logs.insert_one(new_log)
        
        # Efficiently prune beyond 100 logs by finding the 100th record's timestamp (1 doc only)
        cutoff_cursor = db.ping_logs.find({}, {"timestamp": 1}).sort("timestamp", DESCENDING).skip(100).limit(1)
        cutoff_list = list(cutoff_cursor)
        if cutoff_list:
            cutoff_ts = cutoff_list[0]["timestamp"]
            db.ping_logs.delete_many({"timestamp": {"$lte": cutoff_ts}})
    except Exception as e:
        logger.error(f"Error inserting ping log: {e}")

def get_ping_logs(target_id: str, limit: int = 20):
    """Gets recent ping logs for a specific target (used for visual charts)."""
    try:
        logs = db.ping_logs.find({"target_id": str(target_id)}).sort("timestamp", DESCENDING).limit(limit)
        serialized = [serialize_doc(log) for log in logs]
        return serialized[::-1]  # Return in chronological order
    except Exception as e:
        logger.error(f"Error retrieving ping logs: {e}")
        return []

def get_system_stats():
    """Gathers aggregate system-wide performance statistics using aggregation pipeline."""
    try:
        # Single aggregation for target stats (replaces 3 separate count_documents + 1 find)
        pipeline = [
            {"$group": {
                "_id": None,
                "total_targets": {"$sum": 1},
                "active_targets": {"$sum": {"$cond": [{"$eq": ["$active", 1]}, 1, 0]}},
                "up_targets": {"$sum": {"$cond": [{"$and": [{"$eq": ["$active", 1]}, {"$eq": ["$status", "UP"]}]}, 1, 0]}},
                "avg_response_time": {"$avg": {
                    "$cond": [{"$and": [{"$eq": ["$active", 1]}, {"$ne": ["$last_response_time", None]}]},
                               "$last_response_time", None]
                }}
            }}
        ]
        result = list(db.targets.aggregate(pipeline))
        
        if result:
            r = result[0]
            total_targets = r["total_targets"]
            active_targets = r["active_targets"]
            up_targets = r["up_targets"]
            avg_res_time = round(r["avg_response_time"]) if r["avg_response_time"] else 0
        else:
            total_targets = active_targets = up_targets = avg_res_time = 0

        # Uptime from recent logs
        uptime_pct = 100.0
        log_pipeline = [
            {"$sort": {"timestamp": -1}},
            {"$limit": 500},
            {"$group": {
                "_id": None,
                "total": {"$sum": 1},
                "up_count": {"$sum": {"$cond": [{"$eq": ["$status", "UP"]}, 1, 0]}}
            }}
        ]
        log_result = list(db.ping_logs.aggregate(log_pipeline))
        if log_result and log_result[0]["total"] > 0:
            uptime_pct = round((log_result[0]["up_count"] / log_result[0]["total"]) * 100, 1)

        return {
            "total_targets": total_targets,
            "active_targets": active_targets,
            "up_targets": up_targets,
            "down_targets": active_targets - up_targets,
            "avg_response_time_ms": avg_res_time,
            "uptime_percentage": uptime_pct
        }
    except Exception as e:
        logger.error(f"Error getting statistics: {e}")
        return {
            "total_targets": 0,
            "active_targets": 0,
            "up_targets": 0,
            "down_targets": 0,
            "avg_response_time_ms": 0,
            "uptime_percentage": 100.0
        }


# ==========================================
# 3. PINGER / SCHEDULER LAYER
# ==========================================
def response_code_is_healthy(status_code: int) -> bool:
    """Classify if the status code is considered healthy/alive."""
    return 100 <= status_code < 500

# Shared HTTP Client with connection pooling and resource limits
http_client: Optional[httpx.AsyncClient] = None

def get_http_client() -> httpx.AsyncClient:
    """Returns or initializes the singleton AsyncClient to prevent memory leaks from client churn."""
    global http_client
    if http_client is None or http_client.is_closed:
        limits = httpx.Limits(max_keepalive_connections=5, max_connections=15, keepalive_expiry=30.0)
        http_client = httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=True,
            limits=limits,
            verify=False
        )
    return http_client

async def perform_ping(target_id: str, url: str) -> Dict[str, Any]:
    """
    Performs an async GET ping request to the specified URL.
    Uses streaming to read only headers and status code without buffering response body into RAM.
    For https://*instabox.tech targets, reads a small bounded snippet (<= 8 KB) when JSON or error
    responses are returned to detect machine_cooldown payloads.
    """
    headers = {
        "User-Agent": "KeepAliveManager/1.0 (Web-Keep-Alive-Scheduler; https://github.com/google-deepmind/antigravity)",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache"
    }
    
    start_time = time.perf_counter()
    status = "DOWN"
    response_time_ms = 0
    status_code = 0
    error_msg = None
    cooldown_info = None
    client_instance = get_http_client()
    instabox_target = is_instabox_url(url)
    
    try:
        # Stream GET to read status code without downloading response body
        async with client_instance.stream("GET", url, headers=headers) as response:
            elapsed = time.perf_counter() - start_time
            response_time_ms = int(elapsed * 1000)
            status_code = response.status_code

            if instabox_target:
                content_type = (response.headers.get("content-type") or "").lower()
                if "json" in content_type or status_code >= 400 or not content_type:
                    body_buf = bytearray()
                    truncated = False
                    async for chunk in response.aiter_bytes():
                        remaining = COOLDOWN_MAX_BODY_BYTES - len(body_buf)
                        if len(chunk) > remaining:
                            truncated = True
                            break
                        body_buf.extend(chunk)
                    if not truncated and body_buf:
                        cooldown_info = parse_instabox_cooldown(bytes(body_buf))

            if cooldown_info:
                status = "COOLDOWN"
                error_msg = cooldown_info["message"]
            elif response_code_is_healthy(status_code):
                status = "UP"
            else:
                status = "DOWN"
                error_msg = f"HTTP Error Status Code: {status_code}"
                
    except httpx.TimeoutException:
        elapsed = time.perf_counter() - start_time
        response_time_ms = int(elapsed * 1000)
        status_code = 504
        status = "DOWN"
        error_msg = "Connection Timeout (15s)"
    except httpx.ConnectError:
        elapsed = time.perf_counter() - start_time
        response_time_ms = int(elapsed * 1000)
        status_code = 503
        status = "DOWN"
        error_msg = "Connection Refused or Host Unresolved"
    except Exception as e:
        elapsed = time.perf_counter() - start_time
        response_time_ms = int(elapsed * 1000)
        status_code = 0
        status = "DOWN"
        error_msg = str(e)
        
    return {
        "target_id": target_id,
        "status": status,
        "response_time_ms": response_time_ms,
        "status_code": status_code,
        "error_message": error_msg,
        "cooldown_info": cooldown_info
    }

async def ping_and_log_target(target: Dict[str, Any]):
    """Pings a single target, updates targets table status, and writes a log entry."""
    target_id = target["id"]
    url = target["url"]
    name = target["name"]
    
    logger.debug(f"Pinging target '{name}' ({url})...")
    result = await perform_ping(target_id, url)
    
    update_target_ping_status(
        target_id=target_id,
        status=result["status"],
        response_time=result["response_time_ms"],
        status_code=result["status_code"],
        cooldown_info=result.get("cooldown_info"),
        existing_target=target
    )
    
    insert_ping_log(
        target_id=target_id,
        status=result["status"],
        response_time=result["response_time_ms"],
        status_code=result["status_code"],
        error_message=result["error_message"]
    )
    
    if result["status"] == "COOLDOWN":
        cd = result.get("cooldown_info") or {}
        logger.info(
            f"Target '{name}' ({url}) is in machine_cooldown for {cd.get('retry_after_seconds')}s "
            f"(until {cd.get('cooldown_until').isoformat() if cd.get('cooldown_until') else 'unknown'})."
        )
    elif result["status"] == "DOWN":
        logger.warning(f"Target '{name}' ({url}) is DOWN! Code: {result['status_code']}, Error: {result['error_message']}")
    else:
        logger.info(f"Target '{name}' ping OK. Status: {result['status']}, Time: {result['response_time_ms']}ms, Code: {result['status_code']}")

async def scheduler_loop():
    """Infinite background scheduler loop checking for due pings with periodic GC."""
    logger.info("Keep-Alive background scheduler loop started.")
    loop_count = 0
    
    while True:
        try:
            loop_count += 1
            # Explicit garbage collection every 30 loops (5 minutes) to free unreferenced asyncio frames
            if loop_count % 30 == 0:
                gc.collect()
                
            active_targets = get_active_targets()
            now = datetime.datetime.now(DHAKA_TZ)
            
            ping_tasks = []
            for target in active_targets:
                should_ping = False
                cooldown_until = _parse_iso_dhaka(target.get("cooldown_until"))

                if cooldown_until:
                    if now < cooldown_until:
                        # Still cooling down; wait until cooldown completes
                        continue
                    # Cooldown just expired -> start 8-hour countdown and ping immediately
                    sync_expired_cooldown(target, now)
                    should_ping = True
                else:
                    last_pinged_str = target.get("last_pinged_at")
                    interval_minutes = target.get("interval", 10)
                    
                    if not last_pinged_str:
                        should_ping = True
                    else:
                        last_pinged = _parse_iso_dhaka(last_pinged_str)
                        if last_pinged is None:
                            should_ping = True
                        elif (now - last_pinged).total_seconds() >= (interval_minutes * 60):
                            should_ping = True
                
                if should_ping:
                    ping_tasks.append(ping_and_log_target(target))
            
            if ping_tasks:
                logger.info(f"Running {len(ping_tasks)} scheduled keep-alive pings...")
                await asyncio.gather(*ping_tasks, return_exceptions=True)
            else:
                logger.debug("Scheduler tick: no targets due for ping.")
                
        except Exception as e:
            logger.error(f"Error in scheduler loop: {e}", exc_info=True)
            
        await asyncio.sleep(10)


# ==========================================
# 4. SELF-PING / KEEP-ALIVE LOOP
# ==========================================
async def self_ping_loop():
    """Keep-alive self-ping loop to prevent the Alive app itself from sleeping."""
    port = os.environ.get('PORT')
    if not BASE_URL or not port:
        logger.info("Self-ping keep-alive loop skipped (BASE_URL or PORT not set).")
        return

    logger.info(f"Self-ping keep-alive loop started for {BASE_URL} (Port: {port}).")
    fail_count = 0
    MAX_RETRIES = 10
    client_instance = get_http_client()

    while fail_count < MAX_RETRIES:
        try:
            await asyncio.sleep(300)  # Ping every 5 minutes (well within Render's 15-min sleep)
            async with client_instance.stream("GET", BASE_URL) as response:
                if response.status_code < 500:
                    logger.info(f"Self-ping keep-alive successful (HTTP {response.status_code}).")
                    fail_count = 0  # Reset on success
                else:
                    logger.warning(f"Self-ping returned HTTP status {response.status_code}")
        except Exception as e:
            fail_count += 1
            wait_time = min(60 * fail_count, 300)  # Exponential backoff, max 5 min
            logger.error(f"Self-ping failed ({fail_count}/{MAX_RETRIES}): {e}. Retrying in {wait_time}s...")
            await asyncio.sleep(wait_time)

    logger.error(f"Self-ping permanently failed after {MAX_RETRIES} consecutive errors. Loop stopped.")


# ==========================================
# 5. FASTAPI APP & ROUTES
# ==========================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initializing database...")
    init_db()
    
    # Pre-initialize shared HTTP client
    get_http_client()
    
    logger.info("Starting background Keep-Alive pinger...")
    scheduler_task = asyncio.create_task(scheduler_loop())
    
    logger.info("Starting background self-ping keep-alive...")
    self_ping_task = asyncio.create_task(self_ping_loop())
    
    try:
        yield
    finally:
        logger.info("Shutting down background tasks and connection pools...")
        scheduler_task.cancel()
        self_ping_task.cancel()
        
        global http_client, client, active_client
        if http_client and not http_client.is_closed:
            await http_client.aclose()
        if client:
            try:
                client.close()
            except Exception:
                pass
        if active_client:
            try:
                active_client.close()
            except Exception:
                pass
        gc.collect()

app = FastAPI(title="Keep-Alive Manager API", version="1.0.0", lifespan=lifespan)

# CORS middleware for local testing/development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Pydantic Schemas for validation
class TargetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    url: str = Field(..., min_length=5, max_length=500)
    interval: int = Field(10, ge=1, le=1440) # Interval between 1 minute and 24 hours
    order: Optional[int] = Field(None, ge=1)

class TargetUpdate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    url: str = Field(..., min_length=5, max_length=500)
    interval: int = Field(10, ge=1, le=1440)
    order: Optional[int] = Field(None, ge=1)

class TargetToggle(BaseModel):
    active: bool

# API REST Endpoints
@app.get("/api/targets")
def api_get_targets():
    """Fetch all configured keep-alive targets."""
    try:
        targets = get_all_targets()
        now = datetime.datetime.now(DHAKA_TZ)
        for target in targets:
            if target.get("cooldown_until"):
                sync_expired_cooldown(target, now)
        return targets
    except Exception as e:
        logger.error(f"Error fetching targets: {e}")
        raise HTTPException(status_code=500, detail="Internal server error fetching targets")

@app.post("/api/targets")
def api_create_target(target: TargetCreate):
    """Add a new keep-alive app target."""
    try:
        target_id = add_target(name=target.name, url=target.url, interval=target.interval, order=target.order)
        return {"success": True, "id": target_id, "message": "Target added successfully."}
    except DuplicateKeyError:
        raise HTTPException(status_code=400, detail="A keep-alive target with this URL already exists.")
    except Exception as e:
        logger.error(f"Error creating target: {e}")
        raise HTTPException(status_code=500, detail="Internal server error creating target")

@app.put("/api/targets/{target_id}")
def api_update_target(target_id: str, target: TargetUpdate):
    """Update name, URL, interval details, and order of a target."""
    existing = get_target_by_id(target_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Target not found")
    try:
        update_target_details(target_id, name=target.name, url=target.url, interval=target.interval, order=target.order)
        return {"success": True, "message": "Target details updated."}
    except DuplicateKeyError:
        raise HTTPException(status_code=400, detail="A keep-alive target with this URL already exists.")
    except Exception as e:
        logger.error(f"Error updating target: {e}")
        raise HTTPException(status_code=500, detail="Internal server error updating target")

@app.patch("/api/targets/{target_id}/toggle")
def api_toggle_target(target_id: str, toggle: TargetToggle):
    """Toggle target active or inactive state."""
    existing = get_target_by_id(target_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Target not found")
    try:
        active_val = 1 if toggle.active else 0
        toggle_target_active(target_id, active_val)
        return {"success": True, "active": toggle.active, "message": f"Target {'activated' if toggle.active else 'deactivated'}."}
    except Exception as e:
        logger.error(f"Error toggling target state: {e}")
        raise HTTPException(status_code=500, detail="Internal server error toggling target status")

@app.delete("/api/targets/{target_id}")
def api_delete_target(target_id: str):
    """Delete a target and its associated logs."""
    existing = get_target_by_id(target_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Target not found")
    try:
        delete_target(target_id)
        return {"success": True, "message": "Target deleted successfully."}
    except Exception as e:
        logger.error(f"Error deleting target: {e}")
        raise HTTPException(status_code=500, detail="Internal server error deleting target")

class ReorderPayload(BaseModel):
    ordered_ids: List[str]

@app.post("/api/targets/reorder")
def api_reorder_targets(payload: ReorderPayload):
    """Update target order sequence."""
    try:
        ops = [
            UpdateOne({"_id": ObjectId(target_id)}, {"$set": {"order": index + 1}})
            for index, target_id in enumerate(payload.ordered_ids)
            if ObjectId.is_valid(target_id)
        ]
        if ops:
            db.targets.bulk_write(ops, ordered=False)
        return {"success": True, "message": "Targets reordered successfully."}
    except Exception as e:
        logger.error(f"Error reordering targets: {e}")
        raise HTTPException(status_code=500, detail="Internal server error reordering targets")

@app.get("/api/targets/{target_id}/logs")
def api_get_target_logs(target_id: str, limit: int = Query(20, ge=1, le=200)):
    """Get recent ping execution logs for performance graph."""
    existing = get_target_by_id(target_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Target not found")
    try:
        return get_ping_logs(target_id, limit)
    except Exception as e:
        logger.error(f"Error retrieving target logs: {e}")
        raise HTTPException(status_code=500, detail="Internal server error retrieving logs")

@app.post("/api/targets/{target_id}/ping")
async def api_trigger_ping(target_id: str):
    """Perform an instantaneous manual ping, saving execution metrics immediately."""
    target = get_target_by_id(target_id)
    if not target:
        raise HTTPException(status_code=404, detail="Target not found")
    
    try:
        result = await perform_ping(target_id, target["url"])
        
        updated = update_target_ping_status(
            target_id=target_id,
            status=result["status"],
            response_time=result["response_time_ms"],
            status_code=result["status_code"],
            cooldown_info=result.get("cooldown_info"),
            existing_target=target
        )
        
        insert_ping_log(
            target_id=target_id,
            status=result["status"],
            response_time=result["response_time_ms"],
            status_code=result["status_code"],
            error_message=result["error_message"]
        )
        
        cooldown_info = result.get("cooldown_info")
        return {
            "success": True,
            "status": updated.get("status", result["status"]),
            "response_time_ms": result["response_time_ms"],
            "status_code": result["status_code"],
            "error_message": result["error_message"],
            "retry_after_seconds": cooldown_info["retry_after_seconds"] if cooldown_info else None,
            "cooldown_until": updated.get("cooldown_until"),
            "next_cooldown_at": updated.get("next_cooldown_at")
        }
    except Exception as e:
        logger.error(f"Error during manual target ping: {e}")
        raise HTTPException(status_code=500, detail="Internal server error during manual check")

@app.get("/api/stats")
def api_get_system_stats():
    """Retrieve global stats dashboard parameters."""
    try:
        return get_system_stats()
    except Exception as e:
        logger.error(f"Error getting statistics: {e}")
        raise HTTPException(status_code=500, detail="Internal server error loading stats")


# ==========================================
# MONGODB CRUD EXPLORER (DBHANDLER MERGED)
# ==========================================

active_client = None
active_uri = None
active_profile = None


def _mask_mongo_uri(uri: Optional[str]) -> str:
    """Mask username and password in a MongoDB URI before returning it to clients."""
    if not uri:
        return ""
    try:
        parsed = urlsplit(uri)
        if parsed.username is not None or parsed.password is not None:
            host_part = parsed.hostname or ""
            if ":" in host_part:
                host_part = f"[{host_part}]"
            if parsed.port:
                host_part = f"{host_part}:{parsed.port}"
            netloc = f"****:****@{host_part}" if parsed.password is not None else f"****@{host_part}"
            return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
        return uri
    except Exception:
        return re.sub(r"://([^:@/]+)(?::([^@/]*))?@", "://****:****@", uri)


def _sanitize_error_message(msg: str) -> str:
    """Ensure server-configured predefined URI or embedded credentials are not leaked in error details."""
    if PREDEFINED_URI and PREDEFINED_URI in msg:
        msg = msg.replace(PREDEFINED_URI, "<predefined-uri>")
    return re.sub(r"://([^:@/\s]+)(?::([^@/\s]*))?@", "://****:****@", msg)

def db_serialize_doc(doc):
    if doc is None:
        return None
    if isinstance(doc, list):
        return [db_serialize_doc(d) for d in doc]
    if isinstance(doc, dict):
        new_doc = {}
        for k, v in doc.items():
            if isinstance(v, ObjectId):
                new_doc[k] = {"$oid": str(v)}
            elif isinstance(v, datetime.datetime):
                if v.tzinfo is None:
                    v = v.replace(tzinfo=datetime.timezone.utc)
                v_dhaka = v.astimezone(DHAKA_TZ)
                new_doc[k] = {"$date": v_dhaka.isoformat()}
            elif isinstance(v, (dict, list)):
                new_doc[k] = db_serialize_doc(v)
            else:
                new_doc[k] = v
        return new_doc
    return doc

def db_deserialize_doc(doc):
    if doc is None:
        return None
    if isinstance(doc, list):
        return [db_deserialize_doc(d) for d in doc]
    if isinstance(doc, dict):
        new_doc = {}
        for k, v in doc.items():
            if isinstance(v, dict):
                if "$oid" in v:
                    try:
                        new_doc[k] = ObjectId(v["$oid"])
                    except Exception:
                        new_doc[k] = v["$oid"]
                elif "$date" in v:
                    try:
                        new_doc[k] = datetime.datetime.fromisoformat(v["$date"])
                    except Exception:
                        new_doc[k] = v["$date"]
                else:
                    new_doc[k] = db_deserialize_doc(v)
            elif isinstance(v, list):
                new_doc[k] = [db_deserialize_doc(item) for item in v]
            else:
                new_doc[k] = v
        return new_doc
    return doc

def db_get_client():
    global active_client
    if active_client is None:
        raise HTTPException(status_code=400, detail="No active MongoDB connection. Please connect first.")
    return active_client

# Models for Request Bodies
class ConnectRequest(BaseModel):
    uri: Optional[str] = None
    profile: Optional[str] = None

class CreateCollectionRequest(BaseModel):
    db_name: str
    collection_name: str

class DeleteCollectionRequest(BaseModel):
    db_name: str
    collection_name: str

class QueryRequest(BaseModel):
    db_name: str
    collection_name: str
    filter_query: Optional[str] = "{}"
    sort_field: Optional[str] = None
    sort_order: Optional[int] = 1 # 1 = Asc, -1 = Desc
    page: int = 1
    limit: int = 10

class CreateDocumentRequest(BaseModel):
    db_name: str
    collection_name: str
    document: Dict[str, Any]

class UpdateDocumentRequest(BaseModel):
    db_name: str
    collection_name: str
    id_str: str
    document: Dict[str, Any]

class DeleteDocumentRequest(BaseModel):
    db_name: str
    collection_name: str
    id_str: str

# API ENDPOINTS

@app.post("/api/connect")
def connect_db(req: ConnectRequest):
    global active_client, active_uri, active_profile
    new_client = None
    try:
        if req.profile == "predefined":
            if not PREDEFINED_URI:
                raise HTTPException(status_code=400, detail="Predefined MongoDB URL is not configured on the server.")
            target_uri = PREDEFINED_URI
            target_profile = "predefined"
        else:
            target_uri = (req.uri or "").strip()
            if not target_uri:
                raise HTTPException(status_code=400, detail="MongoDB connection URI is required.")
            target_profile = req.profile or "custom"

        # Close previously active client if open to avoid socket/thread leaks
        if active_client is not None:
            try:
                active_client.close()
            except Exception:
                pass
            active_client = None

        # Create client with bounded connection pool and timeouts
        new_client = MongoClient(
            target_uri,
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000,
            socketTimeoutMS=10000,
            maxPoolSize=10,
            minPoolSize=1,
            maxIdleTimeMS=30000
        )
        # Ping the server to trigger connection validation
        new_client.admin.command('ping')
        
        # Save successfully connected client
        active_client = new_client
        new_client = None
        active_uri = target_uri
        active_profile = target_profile
        
        # Get initial list of databases
        dbs = active_client.list_database_names()
        display_uri = "Predefined MongoDB URL" if target_profile == "predefined" else _mask_mongo_uri(target_uri)
        return {
            "status": "success",
            "message": "Successfully connected to MongoDB!",
            "databases": dbs,
            "profile": target_profile,
            "display_uri": display_uri
        }
    except HTTPException:
        raise
    except Exception as e:
        if new_client is not None:
            try:
                new_client.close()
            except Exception:
                pass
        if active_client is not None:
            try:
                active_client.close()
            except Exception:
                pass
        active_client = None
        active_uri = None
        active_profile = None
        raise HTTPException(status_code=400, detail=f"Connection failed: {_sanitize_error_message(str(e))}")

@app.post("/api/disconnect")
def disconnect_db():
    global active_client, active_uri, active_profile
    if active_client:
        active_client.close()
    active_client = None
    active_uri = None
    active_profile = None
    return {"status": "success", "message": "Disconnected from database."}

@app.get("/api/connection-status")
def connection_status():
    global active_client, active_uri, active_profile
    if active_client:
        try:
            active_client.admin.command('ping')
            is_predefined = active_profile == "predefined" or (PREDEFINED_URI and active_uri == PREDEFINED_URI)
            display_uri = "Predefined MongoDB URL" if is_predefined else _mask_mongo_uri(active_uri)
            return {
                "connected": True,
                "profile": "predefined" if is_predefined else active_profile,
                "uri": display_uri
            }
        except Exception:
            try:
                active_client.close()
            except Exception:
                pass
            active_client = None
            active_uri = None
            active_profile = None
    return {"connected": False}

@app.get("/api/databases")
def list_databases():
    client = db_get_client()
    try:
        return {"databases": client.list_database_names()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/storage-stats")
def get_storage_stats(db_name: Optional[str] = Query(None)):
    """Retrieve total taken MongoDB storage across user databases and optional active DB breakdown."""
    client = db_get_client()
    system_dbs = {"local", "admin", "config"}
    try:
        user_used_bytes = 0
        all_dbs_bytes = 0
        db_entries = []
        first_user_db = None

        try:
            list_db_result = client.admin.command("listDatabases")
            for entry in list_db_result.get("databases", []):
                name = entry.get("name")
                size_on_disk = int(entry.get("sizeOnDisk", 0) or 0)
                db_entries.append({"name": name, "sizeOnDisk": size_on_disk})
                if name not in system_dbs:
                    user_used_bytes += size_on_disk
                    if first_user_db is None:
                        first_user_db = name
            all_dbs_bytes = int(list_db_result.get("totalSize") or sum(d["sizeOnDisk"] for d in db_entries))
        except Exception:
            # Fallback if listDatabases command is restricted for this user
            for name in client.list_database_names():
                if name in system_dbs:
                    continue
                if first_user_db is None:
                    first_user_db = name
                try:
                    stats = client[name].command("dbStats")
                    size = int(
                        stats.get("totalSize")
                        if stats.get("totalSize") is not None
                        else (stats.get("storageSize", 0) or 0) + (stats.get("indexSize", 0) or 0)
                    )
                except Exception:
                    size = 0
                user_used_bytes += size
                all_dbs_bytes += size
                db_entries.append({"name": name, "sizeOnDisk": size})

        active_db_stats = None
        fs_total_bytes = None
        probe_db = db_name or first_user_db
        if probe_db:
            try:
                stats = client[probe_db].command("dbStats")
                if stats.get("fsTotalSize"):
                    fs_total_bytes = int(stats.get("fsTotalSize"))
                if db_name:
                    storage_sz = int(stats.get("storageSize", 0) or 0)
                    index_sz = int(stats.get("indexSize", 0) or 0)
                    total_sz = int(
                        stats.get("totalSize")
                        if stats.get("totalSize") is not None
                        else storage_sz + index_sz
                    )
                    active_db_stats = {
                        "name": db_name,
                        "dataSize": int(stats.get("dataSize", 0) or 0),
                        "storageSize": storage_sz,
                        "indexSize": index_sz,
                        "totalSize": total_sz,
                    }
            except Exception:
                pass

        return {
            "total_used_bytes": user_used_bytes,
            "all_dbs_bytes": all_dbs_bytes,
            "default_quota_bytes": 512 * 1024 * 1024,
            "fs_total_bytes": fs_total_bytes,
            "active_db": active_db_stats,
            "databases": db_entries,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/collections")
def list_collections(db_name: str = Query(...)):
    client = db_get_client()
    try:
        db = client[db_name]
        collections_info = []
        for name in sorted(db.list_collection_names()):
            try:
                stats = db.command("collStats", name)
                count = stats.get("count", 0)
                size = stats.get("size", 0)
            except Exception:
                count = 0
                size = 0
            collections_info.append({
                "name": name,
                "count": count,
                "size": size
            })
        return {"collections": collections_info}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/collections/create")
def create_collection(req: CreateCollectionRequest):
    client = db_get_client()
    try:
        db = client[req.db_name]
        db.create_collection(req.collection_name)
        return {"status": "success", "message": f"Collection '{req.collection_name}' created."}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/collections/delete")
def delete_collection(req: DeleteCollectionRequest):
    client = db_get_client()
    try:
        db = client[req.db_name]
        db.drop_collection(req.collection_name)
        return {"status": "success", "message": f"Collection '{req.collection_name}' dropped successfully."}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/documents")
def list_documents(req: QueryRequest):
    client = db_get_client()
    try:
        db = client[req.db_name]
        col = db[req.collection_name]
        
        # Parse query filter
        filter_dict = {}
        if req.filter_query and req.filter_query.strip():
            try:
                raw_dict = json.loads(req.filter_query)
                if not isinstance(raw_dict, dict):
                    raise HTTPException(status_code=400, detail="Search filter must be a JSON object.")
                filter_dict = db_deserialize_doc(raw_dict)
            except HTTPException:
                raise
            except json.JSONDecodeError as je:
                raise HTTPException(status_code=400, detail=f"Invalid JSON in search filter: {str(je)}")
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Filter parse error: {str(e)}")
        
        # Count matching documents
        total_docs = col.count_documents(filter_dict)
        
        # Clamp page and limit to valid bounds
        effective_limit = min(max(req.limit, 1), 100)
        effective_page = max(req.page, 1)
        
        # Prepare pagination & query
        skip_count = (effective_page - 1) * effective_limit
        cursor = col.find(filter_dict)
        
        # Handle sorting
        if req.sort_field and req.sort_field.strip():
            sort_dir = -1 if req.sort_order == -1 else 1
            cursor = cursor.sort(req.sort_field.strip(), sort_dir)
            
        cursor = cursor.skip(skip_count).limit(effective_limit)
        
        documents = list(cursor)
        serialized = [db_serialize_doc(doc) for doc in documents]
        
        return {
            "documents": serialized,
            "total": total_docs,
            "page": effective_page,
            "limit": effective_limit,
            "pages": (total_docs + effective_limit - 1) // effective_limit if total_docs > 0 else 0
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Query error: {str(e)}")

@app.post("/api/documents/create")
def create_document(req: CreateDocumentRequest):
    client = db_get_client()
    try:
        db = client[req.db_name]
        col = db[req.collection_name]
        
        # Parse document, applying custom deserializer for special fields
        document_bson = db_deserialize_doc(req.document)
        
        # Insert document
        result = col.insert_one(document_bson)
        return {
            "status": "success",
            "message": "Document inserted successfully",
            "_id": str(result.inserted_id)
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Insertion failed: {str(e)}")

@app.post("/api/documents/update")
def update_document(req: UpdateDocumentRequest):
    client = db_get_client()
    try:
        db = client[req.db_name]
        col = db[req.collection_name]
        
        # Parse active target document id
        try:
            target_id = ObjectId(req.id_str)
        except Exception:
            target_id = req.id_str  # Use string directly if not an ObjectId
            
        # Parse incoming update payload
        document_bson = db_deserialize_doc(req.document)
        
        # Replace document fields while preserving _id so deleted keys are actually removed
        if "_id" in document_bson:
            del document_bson["_id"]
            
        result = col.replace_one({"_id": target_id}, document_bson)
        
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Document not found or no changes made")
            
        return {
            "status": "success",
            "message": "Document updated successfully"
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Update failed: {str(e)}")

@app.post("/api/documents/delete")
def delete_document(req: DeleteDocumentRequest):
    client = db_get_client()
    try:
        db = client[req.db_name]
        col = db[req.collection_name]
        
        try:
            target_id = ObjectId(req.id_str)
        except Exception:
            target_id = req.id_str
            
        result = col.delete_one({"_id": target_id})
        
        if result.deleted_count == 0:
            raise HTTPException(status_code=404, detail="Document not found.")
            
        return {"status": "success", "message": "Document deleted successfully."}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Deletion failed: {str(e)}")

@app.get("/api/config")
def get_config():
    return {"predefined_available": bool(PREDEFINED_URI)}


# Serve Frontend SPA
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

if not os.path.exists(STATIC_DIR):
    os.makedirs(STATIC_DIR)

@app.get("/")
def serve_index():
    index_file = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return {"message": "Keep-Alive Manager running! Static HTML is being initialized."}

# Mount CSS/JS folders
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    reload_enabled = os.environ.get("RELOAD", "false").lower() in ("true", "1", "t")
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=reload_enabled, access_log=False)
