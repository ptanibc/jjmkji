#!/usr/bin/env python3
"""Telegram dead-bot redirect + admin-only user stats.

• Any message from anyone except the admin → fixed reply:
    💀 This bot is dead.
    ➡️ Try this bot now: @Filterxguru_bot
• Admin commands (only /stats exists):
    /stats       total users + list (ID, name, username)
    /stats 2     page 2 of the list

Environment variables:
  BOT_TOKEN   required — token from @BotFather
  ADMIN_IDS   optional — comma-separated admin IDs (default: 5784080317)

Python 3.7+ standard library only — no dependencies.
"""

import html
import json
import os
import sys
import time
import urllib.error
import urllib.request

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
PAGE_SIZE = 50     # users shown per /stats page
POLL_TIMEOUT = 25  # seconds to long-poll for updates

API = "https://api.telegram.org/bot" + BOT_TOKEN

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


def esc(s):
    return html.escape(str(s), quote=False)


def reply(chat_id, text):
    """Bot's own message with HTML formatting."""
    return api_call(
        "sendMessage",
        chat_id=chat_id,
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True,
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


# ── admin command: /stats ────────────────────────────────────────────────────


def cmd_stats(chat_id, arg):
    users = load_users()
    total = len(users)
    if not total:
        reply(chat_id, "📊 Total users: <b>0</b>")
        return

    try:
        page = max(1, int(arg)) if arg else 1
    except ValueError:
        page = 1
    pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
    page = min(page, pages)

    entries = sorted(users.items())
    start = (page - 1) * PAGE_SIZE
    chunk = entries[start:start + PAGE_SIZE]

    lines = [f"📊 Total users: <b>{total}</b>   (page {page}/{pages})", ""]
    for i, (uid, info) in enumerate(chunk, start=start + 1):
        name = esc(info.get("name") or "?")
        uname = f" @{esc(info['username'])}" if info.get("username") else ""
        lines.append(f"{i}. <code>{uid}</code> — {name}{uname}")
    reply(chat_id, "\n".join(lines))


# ── message handling ─────────────────────────────────────────────────────────


def handle_update(upd):
    msg = upd.get("message")
    if not msg:
        return
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    sender = msg.get("from", {})
    user_id = sender.get("id")
    if chat_id is None or user_id is None:
        return

    # ── admin: the only command is /stats ──
    if user_id in ADMIN_IDS:
        text = (msg.get("text") or msg.get("caption") or "").strip()
        cmd, arg = "", ""
        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd = parts[0].split("@", 1)[0].lower()
            arg = parts[1].strip() if len(parts) > 1 else ""
        if cmd == "/stats":
            cmd_stats(chat_id, arg)
        else:
            reply(chat_id, "Admin command: <code>/stats</code> — show users")
        return

    # ── everyone else: fixed reply (+ remember them) ──
    if chat.get("type") == "private":
        track_user(chat_id, sender)
    reply(chat_id, DEAD_REPLY)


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
    print("▶️  Bot is running — press Ctrl+C to stop.\n")

    offset = 0
    while True:
        res = api_call(
            "getUpdates",
            offset=offset,
            timeout=POLL_TIMEOUT,
            allowed_updates=["message"],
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
