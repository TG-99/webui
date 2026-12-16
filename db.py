import os
import threading
from datetime import datetime, timezone
import bcrypt
import certifi
from dotenv import load_dotenv
from pymongo import IndexModel, MongoClient

load_dotenv()

MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://127.0.0.1:27017/mustdo")

client_kwargs = {
    "serverSelectionTimeoutMS": 5000,
    "connectTimeoutMS": 5000,
    "socketTimeoutMS": 10000,
    "maxPoolSize": 50,
    "minPoolSize": 2,
    "maxConnecting": 4,
    "maxIdleTimeMS": 45000,
    "compressors": ["zlib"],
    "retryWrites": True,
    "retryReads": True,
}
if MONGODB_URI.startswith("mongodb+srv://") or "tls=true" in MONGODB_URI.lower() or "ssl=true" in MONGODB_URI.lower():
    client_kwargs["tlsCAFile"] = certifi.where()

client = MongoClient(MONGODB_URI, **client_kwargs)
db = client.get_default_database(default="mustdo")

users_col = db["users"]
todos_col = db["todos"]
settings_col = db["settings"]


def _init_db():
    """Ensure indexes and default admin exist without blocking server startup."""
    try:
        users_col.create_index("username", unique=True)
        todos_col.create_indexes([
            IndexModel([("user_id", 1), ("deadline", 1)]),
            IndexModel([("completed", 1)]),
        ])
        settings_col.create_index("key", unique=True)

        if not users_col.find_one({"role": "admin"}, {"_id": 1}):
            hashed_pw = bcrypt.hashpw(b"admin123", bcrypt.gensalt(rounds=10)).decode("utf-8")
            users_col.insert_one({
                "username": "admin",
                "password_hash": hashed_pw,
                "role": "admin",
                "telegram_chat_id": "",
                "telegram_bot_token": "",
                "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
            })
            print("Seeded default admin user (admin / admin123)")
    except Exception as e:
        print(f"DB init warning: {e}")


threading.Thread(target=_init_db, daemon=True).start()
