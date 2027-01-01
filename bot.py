#!/usr/bin/env python3
"""Telegram broadcast bot (dead-bot redirect mode).

• Any message from a normal user → fixed reply:
    💀 This bot is dead.
    ➡️ Try this bot now: @Filterxguru_bot
• The admin (default user ID 5784080317) can still broadcast to everyone
  who ever started the bot — useful to announce the new bot.

Environment variables (set BOT_TOKEN in Coolify / your host):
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

SUBSCRIBERS_FILE = os.environ.get("SUBSCRIBERS_FILE", "subscribers.json")
POLL_TIMEOUT = 25   # seconds to long-poll for updates
SEND_DELAY = 0.05   # ~20 msgs/sec, safely under Telegram's 30/sec limit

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


def reply(chat_id, text):
    """Bot's own message with HTML formatting."""
    return api_call(
        "sendMessage",
        chat_id=chat_id,
        text=text,
        parse_mode="HTML",
        disable_web_page_preview=True,
    )


# ── subscriber storage ───────────────────────────────────────────────────────


def load_subscribers():
    try:
        with open(SUBSCRIBERS_FILE, "r", encoding="utf-8") as f:
            return {int(x) for x in json.load(f)}
    except (OSError, ValueError, TypeError):
        return set()


def save_subscribers(subs):
    tmp = SUBSCRIBERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(sorted(subs), f)
    os.replace(tmp, SUBSCRIBERS_FILE)


# ── broadcast ────────────────────────────────────────────────────────────────


def broadcast(admin_chat_id, *, text=None, from_chat_id=None, message_id=None):
    """Send a message to every subscriber, then report back to the admin."""
    subs = load_subscribers()
    if not subs:
        reply(admin_chat_id, "Nobody to send to yet — users subscribe with /start. 🙂")
        return

    sent = removed = failed = 0
    for chat_id in sorted(subs):
        if from_chat_id is not None:
            res = deliver(
                "copyMessage",
                chat_id=chat_id,
                from_chat_id=from_chat_id,
                message_id=message_id,
            )
        else:
            res = deliver("sendMessage", chat_id=chat_id, text=text)
        if res.get("ok"):
            sent += 1
        else:
            desc = (res.get("description") or "").lower()
            if any(k in desc for k in ("blocked", "chat not found", "deactivated",
                                       "initiated", "kicked")):
                subs.discard(chat_id)   # unreachable user — drop them
                removed += 1
            else:
                failed += 1
        time.sleep(SEND_DELAY)

    if removed:
        save_subscribers(subs)
    report = f"📢 Broadcast sent to <b>{sent}</b> subscriber(s)."
    if failed:
        report += f"\n⚠️ {failed} failed (kept for next time)."
    if removed:
        report += f"\n🗑 Removed {removed} user(s) who blocked the bot."
    reply(admin_chat_id, report)
    print(f"[broadcast] sent={sent} failed={failed} removed={removed}")


# ── message handling ─────────────────────────────────────────────────────────


def handle_update(upd):
    msg = upd.get("message")
    if not msg:
        return
    chat_id = msg.get("chat", {}).get("id")
    sender = msg.get("from", {})
    user_id = sender.get("id")
    if chat_id is None or user_id is None:
        return

    text = (msg.get("text") or msg.get("caption") or "").strip()

    # ── everyone except the admin: one fixed reply ──
    if user_id not in ADMIN_IDS:
        if text.startswith("/start"):          # still count them as a subscriber
            subs = load_subscribers()
            if chat_id not in subs:
                subs.add(chat_id)
                save_subscribers(subs)
                print(f"[sub] {chat_id} ({sender.get('username') or sender.get('first_name')})")
        reply(chat_id, DEAD_REPLY)
        return

    # ── admin commands ──
    cmd, arg = "", ""
    if text.startswith("/"):
        parts = text.split(maxsplit=1)
        cmd = parts[0].split("@", 1)[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "/stats":
        reply(chat_id, f"📊 Subscribers: <b>{len(load_subscribers())}</b>")
        return

    if cmd == "/id":
        reply(chat_id, f"🆔 Your Telegram user ID: <code>{user_id}</code>")
        return

    if cmd in ("/broadcast", "/bc"):
        if arg:  # /broadcast some text
            broadcast(chat_id, text=arg)
            return
        answered = msg.get("reply_to_message")  # reply + /broadcast
        if answered:
            broadcast(
                chat_id,
                from_chat_id=answered["chat"]["id"],
                message_id=answered["message_id"],
            )
            return
        reply(
            chat_id,
            "How to broadcast:\n\n"
            "1️⃣ <code>/broadcast Your message here</code>\n"
            "2️⃣ Or send me the message first (photo/video/file), "
            "then reply to it with <code>/broadcast</code>",
        )
        return

    if cmd in ("/start", "/help"):
        reply(
            chat_id,
            "👑 Admin panel\n\n"
            "📢 <code>/broadcast Your text</code> — send to every subscriber\n"
            "↩️ Reply to any message (photo/video/file) with <code>/broadcast</code> "
            "— broadcast that message\n"
            f"📊 <code>/stats</code> — subscriber count (now: <b>{len(load_subscribers())}</b>)",
        )
        return

    if cmd:
        reply(chat_id, "Unknown command. Try /broadcast or /stats.")
    else:
        reply(chat_id, "Got it. To send this to everyone, reply to it with /broadcast. 📢")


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
