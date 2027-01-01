#!/usr/bin/env python3
"""Telegram dead-bot redirect + button-based admin panel.

• Any message from anyone except the admin → fixed reply:
    💀 This bot is dead.
    ➡️ Try this bot now: @Filterxguru_bot
• Admin (default ID 5784080317) sends /start → admin panel with buttons:
    📢 Broadcast  → then send any message → delivered to every user
    👥 Users      → user list with ◀️ ▶️ page buttons

Environment variables:
  BOT_TOKEN   required — token from @BotFather
  ADMIN_IDS   optional — comma-separated admin IDs (default: 5784080317)
  PORT        optional — tiny HTTP port for PaaS health checks (default: 3000)

Python 3.7+ standard library only — no dependencies.
"""

import html
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ─────────────────────────── CONFIG ──────────────────────────────────────────

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")

# Admin user IDs (comma-separated). Env var ADMIN_IDS overrides this default.
_DEFAULT_ADMIN_IDS = "5784080317"

ADMIN_IDS = {
    int(x)
    for x in (os.environ.get("ADMIN_IDS") or _DEFAULT_ADMIN_IDS)
    .replace(" ", "")
    .split(",")
    if x.strip()
}

# Fixed reply for every non-admin message
DEAD_REPLY = "💀 This bot is dead.\n➡️ Try this bot now: @Filterxguru_bot"

USERS_FILE = os.environ.get("USERS_FILE", "users.json")
PAGE_SIZE = 50       # users shown per page
POLL_TIMEOUT = 25    # seconds to long-poll for updates
SEND_DELAY = 0.05    # ~20 msgs/sec, safely under Telegram's 30/sec limit

API = "https://api.telegram.org/bot" + BOT_TOKEN

# chats where the next admin message is broadcast to everyone
PENDING_BROADCAST = set()

# ─────────────────────────────────────────────────────────────────────────────


def api_call(method, **params):
    """POST a Bot API call and return the parsed JSON dict (ok/result/...)."""
    req = urllib.request.Request(
        API + "/" + method,
        data=json.dumps(params).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=POLL_TIMEOUT + 20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:  # 4xx/5xx carry a JSON body
        try:
            return json.loads(err.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "description": str(err)}


def deliver(method, **params):
    """API call with one automatic retry when Telegram asks us to slow down."""
    res = {}
    for attempt in (0, 1):
        res = api_call(method, **params)
        if res.get("ok"):
            return res
        wait = (res.get("parameters") or {}).get("retry_after")
        if wait is not None and attempt == 0:
            time.sleep(int(wait) + 1)
            continue
        return res
    return res


def esc(s):
    return html.escape(str(s), quote=False)


def reply(chat_id, text, markup=None):
    return api_call(
        "sendMessage",
        chat_id=chat_id,
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True,
        **({"reply_markup": markup} if markup else {}),
    )


def edit_msg(chat_id, message_id, text, markup):
    return api_call(
        "editMessageText",
        chat_id=chat_id,
        message_id=message_id,
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=markup,
    )


# ── user tracking ────────────────────────────────────────────────────────────


def load_users():
    """users.json → {user_id: {"name":…, "username":…, "first_seen":…}}"""
    try:
        with open(USERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}

    if isinstance(data, dict):
        items = data.items()
    elif isinstance(data, list):  # legacy format: plain list of IDs
        items = ((x.get("id"), x) if isinstance(x, dict) else (x, {}) for x in data)
    else:
        return {}

    users = {}
    for uid, info in items:
        try:
            users[int(uid)] = info if isinstance(info, dict) else {}
        except (TypeError, ValueError):
            continue
    return users


def save_users(users):
    tmp = USERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(users, f)
    os.replace(tmp, USERS_FILE)


def track_user(chat_id, sender):
    """Remember anyone (except the admin) who messages the bot — once."""
    users = load_users()
    if chat_id in users:
        return
    users[chat_id] = {
        "name": sender.get("first_name") or "",
        "username": sender.get("username") or "",
        "first_seen": time.strftime("%Y-%m-%d"),
    }
    save_users(users)
    print(f"[user] {chat_id} ({sender.get('username') or sender.get('first_name') or '?'})")


# ── admin panel (buttons) ───────────────────────────────────────────────────


def panel_text():
    return (
        "👑 <b>Admin Panel</b>\n\n"
        f"👥 Total users: <b>{len(load_users())}</b>\n\n"
        "Choose an option below:"
    )


def panel_markup():
    return {"inline_keyboard": [
        [{"text": "📢 Broadcast", "callback_data": "broadcast"}],
        [{"text": "👥 Users", "callback_data": "stats:1"}],
    ]}


def send_panel(chat_id):
    return reply(chat_id, panel_text(), markup=panel_markup())


def broadcast_prompt_text():
    return (
        "📢 <b>Broadcast mode ON</b>\n\n"
        f"Now send me any message (text / photo / video / file) — "
        f"it will be delivered to all <b>{len(load_users())}</b> users."
    )


def cancel_markup():
    return {"inline_keyboard": [[
        {"text": "❌ Cancel", "callback_data": "cancel"},
    ]]}


def stats_view(page=1):
    """Build stats text → (text, page, pages)."""
    users = load_users()
    total = len(users)
    if not total:
        return "👥 Users: <b>0</b>", 1, 1
    pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
    page = max(1, min(page, pages))
    entries = sorted(users.items())
    start = (page - 1) * PAGE_SIZE
    chunk = entries[start:start + PAGE_SIZE]
    lines = [f"👥 <b>Users</b> — Total: <b>{total}</b>   (page {page}/{pages})", ""]
    for i, (uid, info) in enumerate(chunk, start=start + 1):
        name = esc(info.get("name") or "?")
        uname = f" @{esc(info['username'])}" if info.get("username") else ""
        lines.append(f"{i}. <code>{uid}</code> — {name}{uname}")
    return "\n".join(lines), page, pages


def stats_markup(page, pages):
    row = []
    if page > 1:
        row.append({"text": "◀️ Prev", "callback_data": f"stats:{page - 1}"})
    if page < pages:
        row.append({"text": "▶️ Next", "callback_data": f"stats:{page + 1}"})
    keyboard = []
    if row:
        keyboard.append(row)
    keyboard.append([{"text": "🏠 Admin Panel", "callback_data": "panel"}])
    return {"inline_keyboard": keyboard}


# ── broadcast ────────────────────────────────────────────────────────────────


def broadcast_message(admin_chat_id, message_id):
    """Copy one of the admin's messages to every user, then report + panel."""
    users = load_users()
    if not users:
        reply(admin_chat_id, "Nobody to send to yet. 🙂")
        send_panel(admin_chat_id)
        return

    sent = removed = failed = 0
    for uid in sorted(users.keys()):
        res = deliver(
            "copyMessage",
            chat_id=uid,
            from_chat_id=admin_chat_id,
            message_id=message_id,
        )
        if res.get("ok"):
            sent += 1
        else:
            desc = (res.get("description") or "").lower()
            if any(k in desc for k in ("blocked", "chat not found", "deactivated",
                                       "initiated", "kicked")):
                users.pop(uid, None)   # unreachable user — drop them
                removed += 1
            else:
                failed += 1
        time.sleep(SEND_DELAY)

    if removed:
        save_users(users)
    report = f"📢 Broadcast sent to <b>{sent}</b> user(s)."
    if failed:
        report += f"\n⚠️ {failed} failed (kept for next time)."
    if removed:
        report += f"\n🗑 Removed {removed} user(s) who blocked the bot."
    reply(admin_chat_id, report)
    send_panel(admin_chat_id)
    print(f"[broadcast] sent={sent} failed={failed} removed={removed}")


# ── message / callback handling ──────────────────────────────────────────────


def handle_callback(cbq):
    """Button presses from the admin panel."""
    data = cbq.get("data") or ""
    msg = cbq.get("message") or {}
    chat_id = msg.get("chat", {}).get("id")
    message_id = msg.get("message_id")
    user_id = cbq.get("from", {}).get("id")

    if user_id not in ADMIN_IDS or chat_id is None:
        api_call("answerCallbackQuery", callback_query_id=cbq.get("id", ""),
                 text="Admin only 🔒")
        return
    api_call("answerCallbackQuery", callback_query_id=cbq.get("id", ""))

    if data == "broadcast":
        PENDING_BROADCAST.add(chat_id)
        edit_msg(chat_id, message_id, broadcast_prompt_text(), cancel_markup())

    elif data == "cancel":
        PENDING_BROADCAST.discard(chat_id)
        edit_msg(chat_id, message_id, panel_text(), panel_markup())

    elif data == "panel":
        PENDING_BROADCAST.discard(chat_id)
        edit_msg(chat_id, message_id, panel_text(), panel_markup())

    elif data.startswith("stats:"):
        try:
            page = int(data.split(":", 1)[1])
        except ValueError:
            page = 1
        text, page, pages = stats_view(page)
        edit_msg(chat_id, message_id, text, stats_markup(page, pages))


def handle_update(upd):
    if "callback_query" in upd:
        handle_callback(upd["callback_query"])
        return

    msg = upd.get("message")
    if not msg:
        return
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    sender = msg.get("from", {})
    user_id = sender.get("id")
    if chat_id is None or user_id is None:
        return

    # ── admin ──
    if user_id in ADMIN_IDS:
        text = (msg.get("text") or msg.get("caption") or "").strip()
        cmd, arg = "", ""
        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd = parts[0].split("@", 1)[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/start", "/panel"):
            send_panel(chat_id)
            return

        if cmd == "/stats":
            try:
                page = max(1, int(arg)) if arg else 1
            except ValueError:
                page = 1
            text_out, page, pages = stats_view(page)
            reply(chat_id, text_out, markup=stats_markup(page, pages))
            return

        if cmd == "/broadcast":
            answered = msg.get("reply_to_message")
            if answered:  # reply + /broadcast → broadcast that message
                broadcast_message(chat_id, answered["message_id"])
            else:         # no reply → enter broadcast mode
                PENDING_BROADCAST.add(chat_id)
                reply(chat_id, broadcast_prompt_text(), markup=cancel_markup())
            return

        if chat_id in PENDING_BROADCAST:
            # broadcast mode: this message goes to everyone
            PENDING_BROADCAST.discard(chat_id)
            broadcast_message(chat_id, msg["message_id"])
            return

        # any other admin text/command → just show the panel
        send_panel(chat_id)
        return

    # ── everyone else: fixed reply (+ remember them) ──
    if chat.get("type") == "private":
        track_user(chat_id, sender)
    reply(chat_id, DEAD_REPLY)


# ── tiny web port (for PaaS health checks) ──────────────────────────────────


def start_web_port():
    """Answer HTTP 200 on PORT so hosting platforms see the app as running."""
    port = int(os.environ.get("PORT", "3000"))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Bot is running\n")

        def log_message(self, *args):  # silence request logging
            pass

    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"🌐 Health check port: {port}")
    except Exception as e:
        print("Web port not started:", e)


# ── main loop ────────────────────────────────────────────────────────────────


def main():
    if not BOT_TOKEN:
        sys.exit(
            "BOT_TOKEN is not set.\n"
            "Add it as an environment variable (Coolify → Environment Variables, or\n"
            "run: BOT_TOKEN=123456:ABC-DEF... python3 bot.py)."
        )

    me = api_call("getMe")
    if not me.get("ok"):
        sys.exit("Telegram rejected the token: " + me.get("description", "unknown error"))
    print(f"✅ Logged in as @{me['result'].get('username', '?')}")

    if ADMIN_IDS:
        print("👑 Admins:", ", ".join(str(a) for a in sorted(ADMIN_IDS)))
    start_web_port()
    print("▶️  Bot is running — press Ctrl+C to stop.\n")

    offset = 0
    while True:
        res = api_call(
            "getUpdates",
            offset=offset,
            timeout=POLL_TIMEOUT,
            allowed_updates=["message", "callback_query"],
        )
        if not res.get("ok"):
            print("getUpdates failed:", res.get("description"), "— retrying in 3s")
            time.sleep(3)
            continue
        for upd in res.get("result", []):
            offset = upd["update_id"] + 1
            try:
                handle_update(upd)
            except Exception as e:
                print("Error handling update:", repr(e))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n👋 Stopped.")
