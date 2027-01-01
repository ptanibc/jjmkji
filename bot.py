#!/usr/bin/env python3
"""Telegram dead-bot redirect + button admin panel + DM backup.

• Any message from anyone except the admin → fixed reply:
    💀 This bot is dead.
    ➡️ Try this bot now: @Filterxguru_bot
• Admin panel (send /start): 📢 Broadcast · 👥 Users · 💾 Backup
  - Broadcast: send a message, then confirm ✅ Send / 📌 Send+Pin / ❌ Cancel
    ("Send+Pin" also pins the broadcast inside every user's chat)
  - Users: user list with ◀️ ▶️ page buttons
  - Backup: merged user data as users_backup.json in the admin's DM —
    exactly ONE file stays (the old one is deleted). Auto-backup runs on
    every new user; on startup the bot restores users from that backup
    (container filesystems are wiped on redeploy).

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
BACKUP_FILENAME = "users_backup.json"
PAGE_SIZE = 50       # users shown per page
POLL_TIMEOUT = 25    # seconds to long-poll for updates
SEND_DELAY = 0.05     # ~20 msgs/sec, safely under Telegram's 30/sec limit

API = "https://api.telegram.org/bot" + BOT_TOKEN

# admin chats waiting for the message to broadcast
PENDING_BROADCAST = set()
# admin chats with a staged broadcast awaiting ✅/📌/❌:
# chat_id -> {"prompt_id", "message_id", "from_chat_id"}
PENDING_CONFIRM = {}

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


def edit_msg(chat_id, message_id, text, markup=None):
    return api_call(
        "editMessageText",
        chat_id=chat_id,
        message_id=message_id,
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True,
        **({"reply_markup": markup} if markup else {}),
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
    run_backup(reason="new user")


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
        [
            {"text": "👥 Users", "callback_data": "stats:1"},
            {"text": "💾 Backup", "callback_data": "backup"},
        ],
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


# ── backup (merged data as ONE pinned file in the admin's DM) ───────────────


def send_document_json(chat_id, filename, payload, caption=""):
    """Upload a JSON payload as a document (multipart/form-data)."""
    boundary = "b0tBouNdArY" + str(time.time_ns())
    content = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
    body = b""
    for name, value in (("chat_id", str(chat_id)), ("caption", caption)):
        if not value:
            continue
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n"
        ).encode("utf-8")
    body += (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="document"; filename="{filename}"\r\n'
        f"Content-Type: application/json\r\n\r\n"
    ).encode("utf-8") + content + b"\r\n"
    body += f"--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        API + "/sendDocument",
        data=body,
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary},
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            return json.loads(err.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "description": str(err)}


def download_json(file_id):
    """Download a bot file and parse it as JSON (returns {} on any failure)."""
    if not file_id:
        return {}
    res = api_call("getFile", file_id=file_id)
    if not res.get("ok"):
        return {}
    path = (res.get("result") or {}).get("file_path", "")
    url = "https://api.telegram.org/file/bot" + BOT_TOKEN + "/" + path
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print("[backup] download failed:", e)
        return {}


def get_pinned_backup(admin_chat_id):
    """Return (message_id, data) of the pinned users_backup.json, or (None, {})."""
    res = api_call("getChat", chat_id=admin_chat_id)
    if not res.get("ok"):
        return None, {}
    pin = (res.get("result") or {}).get("pinned_message") or {}
    doc = pin.get("document") or {}
    if doc.get("file_name") != BACKUP_FILENAME:
        return None, {}          # not our backup — don't touch it
    data = download_json(doc.get("file_id"))
    if not isinstance(data, dict):
        data = {}
    return pin.get("message_id"), data


def merge_users(*sources):
    """Union of user dicts; newer sources win on non-empty values."""
    merged = {}
    for src in sources:
        for uid, info in src.items():
            try:
                uid = int(uid)
            except (TypeError, ValueError):
                continue
            combined = dict(merged.get(uid) or {})
            new = info if isinstance(info, dict) else {}
            combined.update({k: v for k, v in new.items() if v})
            merged[uid] = combined
    return merged


def run_backup(reason=""):
    """Merge pinned backup + current users → ONE file in each admin's DM."""
    if not ADMIN_IDS:
        return
    current = load_users()
    for admin in sorted(ADMIN_IDS):
        old_msg_id, old_data = get_pinned_backup(admin)
        merged = merge_users(old_data, current)
        caption = f"💾 Users backup — {len(merged)} user(s)" + (f" · {reason}" if reason else "")
        res = send_document_json(admin, BACKUP_FILENAME, merged, caption)
        if not res.get("ok"):
            print(f"[backup] failed for {admin}: {res.get('description')}")
            continue
        new_msg = (res.get("result") or {}).get("message_id")
        if new_msg:
            pin = api_call("pinChatMessage", chat_id=admin, message_id=new_msg,
                           disable_notification=True)
            if not pin.get("ok"):
                print("[backup] pin failed:", pin.get("description"))
        if old_msg_id and old_msg_id != new_msg:
            api_call("deleteMessage", chat_id=admin, message_id=old_msg_id)
        print(f"[backup] {admin}: {len(merged)} user(s) ({reason or 'auto'})")


def restore_from_backup():
    """On startup, bring back users from the pinned backup (redeploys wipe data)."""
    if not ADMIN_IDS:
        return
    _, old = get_pinned_backup(sorted(ADMIN_IDS)[0])
    if not old:
        return
    merged = merge_users(old, load_users())
    if merged != load_users():
        save_users(merged)
        print(f"[backup] restored {len(merged)} user(s) from pinned backup")


# ── broadcast ────────────────────────────────────────────────────────────────


def stage_confirm(chat_id, from_chat_id, message_id):
    """Ask the admin: ✅ Send / 📌 Send+Pin / ❌ Cancel."""
    old = PENDING_CONFIRM.get(chat_id)
    if old and old.get("prompt_id"):
        # retire the previous prompt so it can't be confirmed later
        edit_msg(chat_id, old["prompt_id"], "⚠️ Replaced by a newer message.")
    total = len(load_users())
    text = (
        "📢 <b>Ready to broadcast</b>\n\n"
        f"Send to <b>{total}</b> user(s)?\n\n"
        "Choose how to send:"
    )
    markup = {"inline_keyboard": [
        [{"text": "✅ Send", "callback_data": "bc_send"}],
        [{"text": "📌 Send + Pin", "callback_data": "bc_pin"}],
        [{"text": "❌ Cancel", "callback_data": "bc_cancel"}],
    ]}
    res = reply(chat_id, text, markup=markup)
    PENDING_CONFIRM[chat_id] = {
        "prompt_id": (res.get("result") or {}).get("message_id"),
        "message_id": message_id,
        "from_chat_id": from_chat_id,
    }


def broadcast_message(admin_chat_id, message_id, pin=False):
    """Copy one of the admin's messages to every user, then report + panel."""
    users = load_users()
    if not users:
        reply(admin_chat_id, "Nobody to send to yet. 🙂")
        send_panel(admin_chat_id)
        return

    sent = pinned = removed = failed = 0
    for uid in sorted(users.keys()):
        res = deliver(
            "copyMessage",
            chat_id=uid,
            from_chat_id=admin_chat_id,
            message_id=message_id,
        )
        if res.get("ok"):
            sent += 1
            if pin:
                new_id = (res.get("result") or {}).get("message_id")
                if new_id and api_call("pinChatMessage", chat_id=uid,
                                       message_id=new_id,
                                       disable_notification=True).get("ok"):
                    pinned += 1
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
    if pin:
        report += f"\n📌 Pinned in <b>{pinned}</b> chat(s)."
    if failed:
        report += f"\n⚠️ {failed} failed (kept for next time)."
    if removed:
        report += f"\n🗑 Removed {removed} user(s) who blocked the bot."
    reply(admin_chat_id, report)
    send_panel(admin_chat_id)
    print(f"[broadcast] sent={sent} pinned={pinned} failed={failed} removed={removed}")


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
    toast = "✅ Backup sent to DM" if data == "backup" else ""
    api_call("answerCallbackQuery", callback_query_id=cbq.get("id", ""),
             **({"text": toast} if toast else {}))

    if data == "broadcast":
        PENDING_BROADCAST.add(chat_id)
        edit_msg(chat_id, message_id, broadcast_prompt_text(), cancel_markup())

    elif data == "cancel":
        PENDING_BROADCAST.discard(chat_id)
        edit_msg(chat_id, message_id, panel_text(), panel_markup())

    elif data == "panel":
        PENDING_BROADCAST.discard(chat_id)
        edit_msg(chat_id, message_id, panel_text(), panel_markup())

    elif data == "backup":
        run_backup(reason="manual")

    elif data.startswith("stats:"):
        try:
            page = int(data.split(":", 1)[1])
        except ValueError:
            page = 1
        text, page, pages = stats_view(page)
        edit_msg(chat_id, message_id, text, stats_markup(page, pages))

    elif data == "bc_send":
        info = PENDING_CONFIRM.pop(chat_id, None)
        if info:
            if info.get("prompt_id"):
                api_call("deleteMessage", chat_id=chat_id, message_id=info["prompt_id"])
            broadcast_message(chat_id, info["message_id"], pin=False)

    elif data == "bc_pin":
        info = PENDING_CONFIRM.pop(chat_id, None)
        if info:
            if info.get("prompt_id"):
                api_call("deleteMessage", chat_id=chat_id, message_id=info["prompt_id"])
            broadcast_message(chat_id, info["message_id"], pin=True)

    elif data == "bc_cancel":
        info = PENDING_CONFIRM.pop(chat_id, None)
        if info:
            edit_msg(chat_id, info.get("prompt_id"), "❌ Broadcast cancelled.")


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
            if answered:
                stage_confirm(chat_id, answered["chat"]["id"], answered["message_id"])
            else:
                PENDING_BROADCAST.add(chat_id)
                reply(chat_id, broadcast_prompt_text(), markup=cancel_markup())
            return

        if chat_id in PENDING_BROADCAST:
            # broadcast mode: stage this message for confirmation
            PENDING_BROADCAST.discard(chat_id)
            stage_confirm(chat_id, chat_id, msg["message_id"])
            return

        if chat_id in PENDING_CONFIRM:
            # a newer message replaces the staged one
            stage_confirm(chat_id, chat_id, msg["message_id"])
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
    restore_from_backup()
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
