import os
import threading
import time
from datetime import datetime, timedelta, timezone
import requests
from dotenv import load_dotenv
from db import settings_col, todos_col, users_col

load_dotenv()

TZ_OFFSET_HOURS = int(os.getenv("TZ_OFFSET_HOURS", "6"))
TZ_LABEL = os.getenv("TZ_LABEL", "BST")
PRIORITY_EMOJI = {"high": "🔴", "medium": "🟡", "low": "🟢"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_dt(val):
    if not val or isinstance(val, datetime):
        return val
    if isinstance(val, str):
        try:
            return datetime.fromisoformat(val.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            return None
    return None


def get_telegram_bot_token() -> str:
    try:
        token_setting = settings_col.find_one({"key": "telegram_bot_token"}, {"value": 1})
        if token_setting and token_setting.get("value"):
            return token_setting["value"]
    except Exception as e:
        print(f"Error fetching bot token from settings: {e}")
    return os.getenv("TELEGRAM_BOT_TOKEN", "")


def send_telegram_message(token: str, chat_id: str, text: str) -> bool:
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
            timeout=10,
        )
        if response.status_code == 200:
            return True
        print(f"Telegram API Error: {response.status_code} - {response.text}")
    except Exception as e:
        print(f"Failed to send Telegram message: {e}")
    return False


def _compute_interval(now: datetime, deadline: datetime, user_interval: int) -> tuple:
    is_overdue = now > deadline
    if is_overdue:
        return True, min(user_interval, 1)

    remaining = deadline - now
    if remaining <= timedelta(hours=24):
        if remaining <= timedelta(hours=1):
            auto = 1
        elif remaining <= timedelta(hours=2):
            auto = 5
        elif remaining <= timedelta(hours=6):
            auto = 30
        else:
            auto = 60
        return False, min(user_interval, auto)
    return False, user_interval


def check_and_notify_todos():
    global_bot_token = get_telegram_bot_token()
    now = utc_now()

    try:
        todo_proj = {
            "user_id": 1, "title": 1, "description": 1, "priority": 1,
            "deadline": 1, "notification_interval": 1, "last_notified_at": 1,
        }
        incomplete_todos = list(todos_col.find({"completed": False}, todo_proj).batch_size(500))
        if not incomplete_todos:
            return

        user_ids = list({t["user_id"] for t in incomplete_todos})
        user_proj = {"username": 1, "telegram_chat_id": 1, "telegram_bot_token": 1}
        users_map = {u["_id"]: u for u in users_col.find({"_id": {"$in": user_ids}}, user_proj)}

        notified_ids = []
        for todo in incomplete_todos:
            user = users_map.get(todo["user_id"])
            if not user or not user.get("telegram_chat_id"):
                continue

            bot_token = user.get("telegram_bot_token") or global_bot_token
            deadline = _parse_dt(todo.get("deadline"))
            if not bot_token or not deadline:
                continue

            is_overdue, interval_mins = _compute_interval(now, deadline, todo.get("notification_interval", 60))
            last_notified = _parse_dt(todo.get("last_notified_at"))
            if last_notified and (now - last_notified).total_seconds() / 60 < interval_mins:
                continue

            priority = todo.get("priority", "medium")
            status_header = "🚨 <b>OVERDUE TASK WARNING!</b>" if is_overdue else "⏰ <b>UPCOMING TASK REMINDER</b>"
            deadline_str = (deadline + timedelta(hours=TZ_OFFSET_HOURS)).strftime(f"%Y-%m-%d %H:%M {TZ_LABEL}")

            message = (
                f"{status_header}\n\n"
                f"📝 <b>Task:</b> {todo.get('title')}\n"
                f"📝 <b>Description:</b> {todo.get('description', 'No description')}\n"
                f"⚡ <b>Priority:</b> {PRIORITY_EMOJI.get(priority, '🟡')} {priority.capitalize()}\n"
                f"📅 <b>Deadline:</b> <code>{deadline_str}</code>\n\n"
                f"⚠️ This task is incomplete! You will receive continuous notifications "
                f"every {interval_mins} minute(s) until it is completed.\n\n"
                f"👉 Please log in to complete this task and stop notifications."
            )

            print(f"Sending telegram notification for task '{todo.get('title')}' to user '{user.get('username')}'")
            if send_telegram_message(bot_token, user["telegram_chat_id"], message):
                notified_ids.append(todo["_id"])

        if notified_ids:
            todos_col.update_many({"_id": {"$in": notified_ids}}, {"$set": {"last_notified_at": now}})
    except Exception as e:
        print(f"Error in scheduler check loop: {e}")


def start_scheduler_thread():
    def scheduler_loop():
        print("Telegram notifications background scheduler started...")
        while True:
            try:
                check_and_notify_todos()
            except Exception as e:
                print(f"Exception in scheduler thread loop: {e}")
            time.sleep(60)

    thread = threading.Thread(target=scheduler_loop, daemon=True)
    thread.start()
    return thread
