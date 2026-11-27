import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import bcrypt
import jwt
from bson import ObjectId
from bson.errors import InvalidId
from dotenv import load_dotenv
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from db import client, settings_col, todos_col, users_col
from scheduler import start_scheduler_thread

load_dotenv()

PORT = int(os.getenv("PORT", 8000))
JWT_SECRET = os.getenv("JWT_SECRET", "super-secret-jwt-key-for-mustdo-app-2026")

# In-memory user cache to avoid repeat MongoDB user lookups
_USER_CACHE = {}  # user_id_str -> (user_doc, expire_timestamp)


def get_cached_user(user_id_str: str):
    cached = _USER_CACHE.get(user_id_str)
    if cached and cached[1] > time.time():
        return cached[0]
    return None


def set_cached_user(user_id_str: str, user_doc: dict, ttl: int = 120):
    _USER_CACHE[user_id_str] = (user_doc, time.time() + ttl)


def invalidate_user_cache(user_id_str: str):
    _USER_CACHE.pop(user_id_str, None)


@asynccontextmanager
async def lifespan(app: FastAPI):
    start_scheduler_thread()
    yield


app = FastAPI(
    title="MustDO REST API",
    description="Backend API for the themeable Deadline TODO App with Telegram Notifications",
    version="1.1.0",
    lifespan=lifespan,
)

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(PyMongoError)
async def mongo_exception_handler(request: Request, exc: PyMongoError):
    print(f"[Database Error] {exc}")
    return JSONResponse(
        status_code=503,
        content={"detail": "Database unavailable. Please ensure MongoDB Atlas IP whitelist allows 0.0.0.0/0 and MONGODB_URI is valid."},
    )


@app.get("/health")
@app.get("/api/health")
def health_check():
    db_connected = False
    try:
        if client is not None:
            client.admin.command("ping")
            db_connected = True
    except Exception:
        pass
    return {"status": "healthy" if db_connected else "degraded", "database": "connected" if db_connected else "disconnected"}


# ----------------- HELPERS -----------------

def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(dt) -> Optional[str]:
    return (dt.isoformat() + "Z") if dt else None


def _parse_deadline(raw: str) -> datetime:
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid date format. Use ISO-8601 (YYYY-MM-DDTHH:MM)")


def validate_object_id(id_str: str) -> ObjectId:
    try:
        return ObjectId(id_str)
    except (InvalidId, TypeError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid ID format")


# ----------------- JWT HELPERS & DEPENDENCIES -----------------

def create_access_token(user_id: str, role: str) -> str:
    payload = {"sub": user_id, "role": role, "exp": utc_now() + timedelta(days=7)}
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def get_current_user(authorization: Optional[str] = Header(None)):
    if not authorization:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authorization header missing")
    try:
        scheme, token = authorization.split()
        if scheme.lower() != "bearer":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid authentication scheme")

        user_id = jwt.decode(token, JWT_SECRET, algorithms=["HS256"]).get("sub")
        if not user_id:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload")

        cached = get_cached_user(user_id)
        if cached:
            return cached

        user = users_col.find_one({"_id": validate_object_id(user_id)}, {"password_hash": 0})
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")

        set_cached_user(user_id, user)
        return user
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has expired")
    except (jwt.InvalidTokenError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid authentication token")


def require_admin(current_user=Depends(get_current_user)):
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrative privileges required")
    return current_user


# ----------------- SERIALIZATION HELPERS -----------------

def serialize_user(user) -> dict:
    return {
        "id": str(user["_id"]),
        "username": user["username"],
        "role": user["role"],
        "telegram_chat_id": user.get("telegram_chat_id", ""),
        "telegram_bot_token": user.get("telegram_bot_token", ""),
        "created_at": _iso(user.get("created_at")),
    }


def serialize_todo(todo) -> dict:
    return {
        "id": str(todo["_id"]),
        "user_id": str(todo["user_id"]),
        "title": todo["title"],
        "description": todo.get("description", ""),
        "deadline": _iso(todo.get("deadline")),
        "completed": todo.get("completed", False),
        "priority": todo.get("priority", "medium"),
        "notification_interval": todo.get("notification_interval", 60),
        "last_notified_at": _iso(todo.get("last_notified_at")),
        "created_at": _iso(todo.get("created_at")),
    }


def _fetch_user_todos(user_id: ObjectId) -> List[dict]:
    cursor = todos_col.find({"user_id": user_id}).sort("deadline", 1).batch_size(500)
    return [serialize_todo(t) for t in cursor]


# ----------------- PYDANTIC SCHEMAS -----------------

class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=6)


class LoginRequest(BaseModel):
    username: str
    password: str


class ProfileUpdateRequest(BaseModel):
    password: Optional[str] = None
    telegram_chat_id: str
    telegram_bot_token: Optional[str] = ""


class TodoCreateRequest(BaseModel):
    title: str = Field(..., min_length=1)
    description: Optional[str] = ""
    deadline: str
    priority: str = "medium"
    notification_interval: int = 60


class TodoUpdateRequest(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    deadline: Optional[str] = None
    priority: Optional[str] = None
    notification_interval: Optional[int] = None
    completed: Optional[bool] = None


class SettingUpdateRequest(BaseModel):
    telegram_bot_token: str


# ----------------- AUTHENTICATION API -----------------

@app.post("/api/auth/register")
def register(req: RegisterRequest):
    clean_username = (req.username or "").strip().lower()
    clean_password = req.password or ""

    if not 3 <= len(clean_username) <= 50:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username must be between 3 and 50 characters")
    if len(clean_password) < 6:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Password must be at least 6 characters")
    if users_col.find_one({"username": clean_username}, {"_id": 1}):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username already taken")

    hashed_pw = bcrypt.hashpw(clean_password.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")
    new_user = {
        "username": clean_username,
        "password_hash": hashed_pw,
        "role": "user",
        "telegram_chat_id": "",
        "telegram_bot_token": "",
        "created_at": utc_now(),
    }
    new_user["_id"] = users_col.insert_one(new_user).inserted_id

    user_id_str = str(new_user["_id"])
    set_cached_user(user_id_str, new_user)
    return {
        "token": create_access_token(user_id_str, new_user["role"]),
        "user": serialize_user(new_user),
        "todos": [],
    }


@app.post("/api/auth/login")
def login(req: LoginRequest):
    raw_username = (req.username or "").strip()
    raw_password = req.password or ""
    if not raw_username or not raw_password:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Username and password are required")

    lower_username = raw_username.lower()
    query = {"username": lower_username} if raw_username == lower_username else {"username": {"$in": [lower_username, raw_username]}}
    user = users_col.find_one(query)

    is_correct = False
    if user:
        try:
            is_correct = bcrypt.checkpw(raw_password.encode("utf-8"), user["password_hash"].encode("utf-8"))
        except Exception:
            pass
    if not is_correct:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")

    user.pop("password_hash", None)
    user_id_str = str(user["_id"])
    set_cached_user(user_id_str, user)
    return {
        "token": create_access_token(user_id_str, user["role"]),
        "user": serialize_user(user),
        "todos": _fetch_user_todos(user["_id"]),
    }


@app.get("/api/auth/me")
def get_me(include_todos: bool = False, current_user=Depends(get_current_user)):
    data = serialize_user(current_user)
    if include_todos:
        data["todos"] = _fetch_user_todos(current_user["_id"])
    return data


@app.put("/api/auth/profile")
def update_profile(req: ProfileUpdateRequest, current_user=Depends(get_current_user)):
    update_data = {
        "telegram_chat_id": (req.telegram_chat_id or "").strip(),
        "telegram_bot_token": (req.telegram_bot_token or "").strip(),
    }
    if req.password and len(req.password.strip()) >= 6:
        update_data["password_hash"] = bcrypt.hashpw(req.password.strip().encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")

    user_id = current_user["_id"]
    updated_user = users_col.find_one_and_update(
        {"_id": user_id},
        {"$set": update_data},
        projection={"password_hash": 0},
        return_document=ReturnDocument.AFTER,
    )
    user_id_str = str(user_id)
    invalidate_user_cache(user_id_str)
    if updated_user:
        set_cached_user(user_id_str, updated_user)
    return serialize_user(updated_user or current_user)


# ----------------- TODO MANAGEMENT API -----------------

@app.get("/api/todos")
def list_todos(current_user=Depends(get_current_user)):
    return _fetch_user_todos(current_user["_id"])


@app.post("/api/todos")
def create_todo(req: TodoCreateRequest, current_user=Depends(get_current_user)):
    parsed_deadline = _parse_deadline(req.deadline)
    now = utc_now()
    interval = 60 if (parsed_deadline - now) <= timedelta(hours=24) else req.notification_interval

    new_todo = {
        "user_id": current_user["_id"],
        "title": req.title,
        "description": req.description,
        "deadline": parsed_deadline,
        "completed": False,
        "priority": req.priority,
        "notification_interval": interval,
        "last_notified_at": None,
        "created_at": now,
    }
    new_todo["_id"] = todos_col.insert_one(new_todo).inserted_id
    return serialize_todo(new_todo)


@app.put("/api/todos/{todo_id}")
def update_todo(todo_id: str, req: TodoUpdateRequest, current_user=Depends(get_current_user)):
    oid = validate_object_id(todo_id)
    uid = current_user["_id"]
    now = utc_now()

    update_data = {}
    for field in ("title", "description", "priority", "notification_interval"):
        val = getattr(req, field)
        if val is not None:
            update_data[field] = val
    if req.completed is not None:
        update_data["completed"] = req.completed
        if req.completed:
            update_data["last_notified_at"] = None

    deadline = None
    if req.deadline is not None:
        deadline = _parse_deadline(req.deadline)
        update_data["deadline"] = deadline
    elif update_data:
        existing = todos_col.find_one({"_id": oid, "user_id": uid}, {"deadline": 1})
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Todo task not found")
        deadline = existing.get("deadline")
        if isinstance(deadline, str):
            try:
                deadline = datetime.fromisoformat(deadline.replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                deadline = None

    if deadline and (deadline - now) <= timedelta(hours=24):
        update_data["notification_interval"] = 60

    if not update_data:
        todo = todos_col.find_one({"_id": oid, "user_id": uid})
        if not todo:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Todo task not found")
        return serialize_todo(todo)

    updated_todo = todos_col.find_one_and_update(
        {"_id": oid, "user_id": uid},
        {"$set": update_data},
        return_document=ReturnDocument.AFTER,
    )
    if not updated_todo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Todo task not found")
    return serialize_todo(updated_todo)


@app.post("/api/todos/{todo_id}/toggle")
def toggle_todo(todo_id: str, current_user=Depends(get_current_user)):
    oid = validate_object_id(todo_id)
    updated_todo = todos_col.find_one_and_update(
        {"_id": oid, "user_id": current_user["_id"]},
        [{"$set": {
            "completed": {"$not": [{"$ifNull": ["$completed", False]}]},
            "last_notified_at": {
                "$cond": [{"$ifNull": ["$completed", False]}, "$last_notified_at", None]
            },
        }}],
        return_document=ReturnDocument.AFTER,
    )
    if not updated_todo:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Todo task not found")
    return serialize_todo(updated_todo)


@app.delete("/api/todos/{todo_id}")
def delete_todo(todo_id: str, current_user=Depends(get_current_user)):
    oid = validate_object_id(todo_id)
    if todos_col.delete_one({"_id": oid, "user_id": current_user["_id"]}).deleted_count == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Todo task not found")
    return {"message": "Todo task deleted successfully"}


# ----------------- ADMIN API SECTION -----------------

@app.get("/api/admin/users")
def admin_list_users(current_user=Depends(require_admin)):
    all_users = list(users_col.find({}, {"password_hash": 0}).batch_size(500))
    user_ids = [u["_id"] for u in all_users]
    pipeline = [
        {"$match": {"user_id": {"$in": user_ids}}},
        {"$group": {
            "_id": "$user_id",
            "total": {"$sum": 1},
            "completed": {"$sum": {"$cond": ["$completed", 1, 0]}},
        }},
    ]
    stats_map = {doc["_id"]: doc for doc in todos_col.aggregate(pipeline)}
    return [
        {
            "user": serialize_user(u),
            "stats": {
                "total_todos": (s := stats_map.get(u["_id"], {})).get("total", 0),
                "completed_todos": s.get("completed", 0),
                "pending_todos": s.get("total", 0) - s.get("completed", 0),
            },
        }
        for u in all_users
    ]


@app.get("/api/admin/settings")
def admin_get_settings(current_user=Depends(require_admin)):
    bot_token = settings_col.find_one({"key": "telegram_bot_token"}, {"value": 1})
    return {"telegram_bot_token": bot_token["value"] if bot_token else os.getenv("TELEGRAM_BOT_TOKEN", "")}


@app.post("/api/admin/settings")
def admin_save_settings(req: SettingUpdateRequest, current_user=Depends(require_admin)):
    settings_col.update_one(
        {"key": "telegram_bot_token"},
        {"$set": {"value": req.telegram_bot_token}},
        upsert=True,
    )
    return {"message": "Telegram Bot Token updated successfully"}


# ----------------- STATIC FILES AND SPA ROUTING -----------------

os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/{catchall:path}")
def serve_spa(catchall: str = None):
    if catchall and catchall.startswith("api/"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API endpoint not found")
    index_path = os.path.join("static", "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"status": "Running", "message": "FastAPI is running! Create static/index.html to display the gorgeous user interface."}


if __name__ == "__main__":
    import uvicorn
    print(f"Starting MustDO Web Server on port {PORT}...")
    uvicorn.run("app:app", host="0.0.0.0", port=PORT, reload=True)
