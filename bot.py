#!/usr/bin/env python3
"""Telegram dead-bot redirect + button admin panel + DM backup — multi-bot.

• Runs one OR MORE bots side by side in a single process (same code, same
  admins). Every bot does exactly the same job.
• Any message from anyone except the admin → a random funny "this bot is
  dead" reply (a different one each time) pointing to @Filterxguru_bot.
• Admin panel (send /start): 📢 Broadcast · 👥 Users · 💾 Backup
  - Broadcast: send a message, then confirm ✅ Send / 📌 Send+Pin / ❌ Cancel
    ("Send+Pin" pins the broadcast inside every user's chat)
  - Users: user list with ◀️ ▶️ page buttons
  - Backup: merged user data as users_backup.json in the admin's DM —
    exactly ONE file stays (the old one is deleted) and it is NOT pinned.
    Auto-backup runs on every new user; on startup each bot restores its
    users from its latest backup (container filesystems are wiped on
    redeploy). The pointer to the latest backup is kept in the admin-only
    /backup command's description, so no pin is needed.

Environment variables:
  BOT_TOKEN    required — token of the first bot (from @BotFather)
  BOT_TOKEN_2  optional — token of a second bot (BOT_TOKEN_3 … also work)
  BOT_TOKENS   optional — extra tokens, comma-separated
  ADMIN_IDS    optional — comma-separated admin IDs (default: 5784080317)
  PORT         optional — HTTP port for health checks + webhooks (default: 3000)
  PUBLIC_URL   optional — this app's public https URL (for bridge mode)
  FORWARD_URL_<bot_id>  optional — force a forward target for a bot

Bridge mode: if a bot is already attached to another service by webhook,
this app takes the webhook over, handles every update itself AND forwards
the raw update to that service, so both keep working on the same bot.

Python 3.7+ standard library only — no dependencies.
"""

import hashlib
import html
import json
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ─────────────────────────── CONFIG ──────────────────────────────────────────


def _collect_tokens():
    tokens = []
    for key in ["BOT_TOKEN"] + [f"BOT_TOKEN_{i}" for i in range(2, 11)]:
        val = (os.environ.get(key) or "").strip()
        if val:
            tokens.append(val)
    for val in (os.environ.get("BOT_TOKENS") or "").split(","):
        val = val.strip()
        if val:
            tokens.append(val)
    seen, unique = set(), []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


BOT_TOKENS = _collect_tokens()

# Admin user IDs (comma-separated). Env var ADMIN_IDS overrides this default.
_DEFAULT_ADMIN_IDS = "5784080317"

ADMIN_IDS = {
    int(x)
    for x in (os.environ.get("ADMIN_IDS") or _DEFAULT_ADMIN_IDS)
    .replace(" ", "")
    .split(",")
    if x.strip()
}

NEW_BOT = "@Filterxguru_bot"

# Funny "this bot is dead" replies — one is picked at random every time
# (never the same one twice in a row for the same user).
DEAD_REPLIES = [
    "💀 Ye bot mar chuka hai. RIP 🪦\n➡️ Naya wala zinda hai: {bot}",
    "⚰️ Bhai yahan ab koi nahi rehta… sirf bhoot 👻\n➡️ Asli party yahan hai: {bot}",
    "🪦 Is bot ki aatma ko shanti mile 🙏\n➡️ Uska reincarnation: {bot}",
    "😵 Bot ne duniya chhod di, filmein nahi chhodi!\n➡️ Filmein yahan milengi: {bot}",
    "📵 Aap jis bot ko message kar rahe hain, wo is duniya me nahi hai.\n➡️ Kripya yahan try karein: {bot}",
    "🧟 Main zombie bot hoon, sirf 'dead' bolna aata hai 🧠\n➡️ Zinda bot: {bot}",
    "💤 Bot so gaya… hamesha ke liye 😴\n➡️ Jaaga hua bot: {bot}",
    "🚑 Doctor ne jawab de diya, bot nahi bacha 🩺\n➡️ Healthy wala bot: {bot}",
    "👻 Boo! Ye bot ab bhoot ban chuka hai\n➡️ Insaano wala bot: {bot}",
    "🔌 Bot ka plug nikal gaya aur wapas nahi laga ⚡\n➡️ Chalu bot: {bot}",
    "🕯️ Do minute ka maun rakhiye… bot ab nahi raha\n➡️ Ab yahan chaliye: {bot}",
    "🏚️ Ye ghar khaali ho chuka hai, naye ghar me shift ho gaye 🚚\n➡️ Naya pata: {bot}",
    "🦕 Ye bot dinosaur ki tarah extinct ho gaya 🌋\n➡️ Latest model: {bot}",
    "📴 Switched off. Forever. No recharge possible 😅\n➡️ Full charge wala bot: {bot}",
    "🙈 Kitna bhi message karo, murda wapas nahi aata bhai\n➡️ Zinda bot: {bot}",
    "🥀 Kabhi yahan bhi raunak thi… ab sirf dead pixels hain\n➡️ Raunak yahan hai: {bot}",
    "💀 Error 404: Bot ki zindagi not found\n➡️ Working bot: {bot}",
    "🐢 Itna late aaye ki bot hi chal basa 😂\n➡️ Jaldi jaao yahan: {bot}",
    "🎬 The End. Is bot ki picture khatam ho gayi 🍿\n➡️ Sequel yahan chal raha hai: {bot}",
    "🪦 Here lies this bot. Ab sirf memories baaki hain 😢\n➡️ Nayi memories yahan banao: {bot}",
    "☠️ Bot ne retirement le li, pension bhi nahi maangi\n➡️ Naya employee: {bot}",
    "🧹 Yahan safai ho chuki hai, sab shift ho gaya\n➡️ Saman yahan mila: {bot}",
    "📞 Aapka call is samay uplabdh nahi hai… kabhi bhi nahi 😜\n➡️ Yahan try karein: {bot}",
    "🦴 Bot ki sirf haddiyan bachi hain 🐕\n➡️ Puri body yahan hai: {bot}",
    "🌚 Is bot ka sooraj doob gaya\n➡️ Naya savera: {bot}",
    "🚪 Dukaan band ho gayi, shutter down 🔒\n➡️ Nayi dukaan: {bot}",
    "😇 Bot upar chala gaya, swarg me movies dekh raha hai\n➡️ Aap yahan dekho: {bot}",
    "🤖💥 Bot phat gaya. Tukde bhi nahi mile\n➡️ Naya bot: {bot}",
    "🐓 Murgi pehle aayi ya anda, pata nahi… par bot pakka chala gaya\n➡️ Yahan jao: {bot}",
    "📜 Vasiyat me likha tha: 'Sabko yahan bhej dena' 👇\n➡️ {bot}",
]

USERS_FILE = os.environ.get("USERS_FILE", "users.json")
BACKUP_FILENAME = "users_backup.json"
PAGE_SIZE = 50       # users shown per page
POLL_TIMEOUT = 25    # seconds to long-poll for updates
SEND_DELAY = 0.05    # ~20 msgs/sec, safely under Telegram's 30/sec limit

REF_RE = re.compile(r"ref:(\S+)")
FWD_RE = re.compile(r"fwd:(\S+)")

# Public HTTPS address of this app (used for webhook "bridge" mode).
PUBLIC_URL = (os.environ.get("PUBLIC_URL")
              or "https://jjmkji-b2013b.92.4.67.188.sslip.io").rstrip("/")

DEFAULT_ALLOWED_UPDATES = ["message", "callback_query"]

# hook id -> Bot, for bots running in webhook (bridge) mode
WEBHOOK_BOTS = {}

# ─────────────────────────────────────────────────────────────────────────────


def esc(s):
    return html.escape(str(s), quote=False)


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


class Bot:
    """One Telegram bot. Several of these run side by side."""

    def __init__(self, token, users_file):
        self.token = token
        self.api = "https://api.telegram.org/bot" + token
        self.users_file = users_file
        self.username = "?"
        self.lock = threading.RLock()
        # admin chats waiting for the message to broadcast
        self.pending_broadcast = set()
        # admin chats with a staged broadcast awaiting ✅/📌/❌
        self.pending_confirm = {}
        # chat_id -> index of the last dead reply sent (avoid repeats)
        self.last_dead = {}
        # bridge mode: updates arrive by webhook and are also forwarded here
        self.bot_id = token.split(":", 1)[0]
        digest = hashlib.sha256(("hook:" + token).encode("utf-8")).hexdigest()
        self.hook_id = digest[:24]
        self.hook_secret = digest[24:56]
        self.webhook_mode = False
        self.forward_url = ""
        self.allowed_updates = list(DEFAULT_ALLOWED_UPDATES)

    def log(self, *args):
        print(f"[@{self.username}]", *args, flush=True)

    # ── Bot API ─────────────────────────────────────────────────────────────

    def api_call(self, method, **params):
        """POST a Bot API call and return the parsed JSON dict."""
        req = urllib.request.Request(
            self.api + "/" + method,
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
        except Exception as err:
            return {"ok": False, "description": str(err)}

    def deliver(self, method, **params):
        """API call with one automatic retry when Telegram asks us to slow down."""
        res = {}
        for attempt in (0, 1):
            res = self.api_call(method, **params)
            if res.get("ok"):
                return res
            wait = (res.get("parameters") or {}).get("retry_after")
            if wait is not None and attempt == 0:
                time.sleep(int(wait) + 1)
                continue
            return res
        return res

    def reply(self, chat_id, text, markup=None):
        return self.api_call(
            "sendMessage",
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            **({"reply_markup": markup} if markup else {}),
        )

    def edit_msg(self, chat_id, message_id, text, markup=None):
        return self.api_call(
            "editMessageText",
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            **({"reply_markup": markup} if markup else {}),
        )

    # ── dead reply ──────────────────────────────────────────────────────────

    def dead_reply_text(self, chat_id):
        choices = list(range(len(DEAD_REPLIES)))
        last = self.last_dead.get(chat_id)
        if last is not None and len(choices) > 1:
            choices.remove(last)
        idx = random.choice(choices)
        self.last_dead[chat_id] = idx
        return esc(DEAD_REPLIES[idx].format(bot=NEW_BOT))

    # ── user tracking ───────────────────────────────────────────────────────

    def load_users(self):
        """users file → {user_id: {"name":…, "username":…, "first_seen":…}}"""
        try:
            with open(self.users_file, "r", encoding="utf-8") as f:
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

    def save_users(self, users):
        with self.lock:
            tmp = self.users_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(users, f)
            os.replace(tmp, self.users_file)

    def track_user(self, chat_id, sender):
        """Remember anyone (except the admin) who messages the bot — once."""
        with self.lock:
            users = self.load_users()
            if chat_id in users:
                return
            users[chat_id] = {
                "name": sender.get("first_name") or "",
                "username": sender.get("username") or "",
                "first_seen": time.strftime("%Y-%m-%d"),
            }
            self.save_users(users)
        self.log(f"[user] {chat_id} ({sender.get('username') or sender.get('first_name') or '?'})")
        threading.Thread(target=self.run_backup, kwargs={"reason": "new user"},
                         daemon=True).start()

    # ── admin panel (buttons) ───────────────────────────────────────────────

    def panel_text(self):
        return (
            "👑 <b>Admin Panel</b>\n\n"
            f"🤖 Bot: @{esc(self.username)}\n"
            f"👥 Total users: <b>{len(self.load_users())}</b>\n\n"
            "Choose an option below:"
        )

    @staticmethod
    def panel_markup():
        return {"inline_keyboard": [
            [{"text": "📢 Broadcast", "callback_data": "broadcast"}],
            [
                {"text": "👥 Users", "callback_data": "stats:1"},
                {"text": "💾 Backup", "callback_data": "backup"},
            ],
        ]}

    def send_panel(self, chat_id):
        return self.reply(chat_id, self.panel_text(), markup=self.panel_markup())

    def broadcast_prompt_text(self):
        return (
            "📢 <b>Broadcast mode ON</b>\n\n"
            f"Now send me any message (text / photo / video / file) — "
            f"it will be delivered to all <b>{len(self.load_users())}</b> users."
        )

    @staticmethod
    def cancel_markup():
        return {"inline_keyboard": [[
            {"text": "❌ Cancel", "callback_data": "cancel"},
        ]]}

    def stats_view(self, page=1):
        """Build stats text → (text, page, pages)."""
        users = self.load_users()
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

    @staticmethod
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

    # ── backup (ONE unpinned file in the admin's DM) ────────────────────────

    def send_document_json(self, chat_id, filename, payload, caption=""):
        """Upload a JSON payload as a document (multipart/form-data)."""
        boundary = "b0tBouNdArY" + str(time.time_ns())
        content = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
        body = b""
        for name, value in (("chat_id", str(chat_id)), ("caption", caption),
                            ("disable_notification", "true")):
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
            self.api + "/sendDocument",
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
        except Exception as err:
            return {"ok": False, "description": str(err)}

    def download_json(self, file_id):
        """Download a bot file and parse it as JSON (returns {} on any failure)."""
        if not file_id:
            return {}
        res = self.api_call("getFile", file_id=file_id)
        if not res.get("ok"):
            return {}
        path = (res.get("result") or {}).get("file_path", "")
        url = "https://api.telegram.org/file/bot" + self.token + "/" + path
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                data = json.loads(r.read().decode("utf-8"))
                return data if isinstance(data, dict) else {}
        except Exception as e:
            self.log("[backup] download failed:", e)
            return {}

    # The pointer to the latest backup (file_id + message_id) is stored in the
    # description of an admin-only "/backup" command — it survives redeploys
    # and needs no pinned message.

    def get_meta(self, admin):
        """Read the admin-only command descriptions → {"backup": desc, "bridge": desc}."""
        res = self.api_call("getMyCommands",
                            scope={"type": "chat", "chat_id": admin})
        return {c.get("command"): c.get("description") or ""
                for c in (res.get("result") or [])}

    def set_meta(self, admin, backup_ref=None, forward_url=None):
        """Write the admin-only commands, keeping whatever is not being changed."""
        meta = self.get_meta(admin)
        backup_desc = meta.get("backup") or "💾 Backup now"
        bridge_desc = meta.get("bridge") or ""
        if backup_ref:
            backup_desc = f"💾 Backup now · ref:{backup_ref}"
        if forward_url is not None:
            bridge_desc = f"🔁 Bridge status · fwd:{forward_url}" if forward_url else ""
        commands = [
            {"command": "start", "description": "👑 Admin panel"},
            {"command": "backup", "description": backup_desc[:256]},
        ]
        if bridge_desc:
            commands.append({"command": "bridge", "description": bridge_desc[:256]})
        res = self.api_call("setMyCommands", commands=commands,
                            scope={"type": "chat", "chat_id": admin})
        if not res.get("ok"):
            self.log("[meta] could not save:", res.get("description"))

    def get_backup_ref(self, admin):
        m = REF_RE.search(self.get_meta(admin).get("backup") or "")
        if not m:
            return None, None
        file_id, _, msg_id = m.group(1).rpartition(":")
        try:
            return file_id, int(msg_id)
        except ValueError:
            return m.group(1), None

    def set_backup_ref(self, admin, file_id, msg_id):
        self.set_meta(admin, backup_ref=f"{file_id}:{msg_id}")

    def get_legacy_pinned_backup(self, admin):
        """Old versions pinned the backup — read it once so nothing is lost."""
        res = self.api_call("getChat", chat_id=admin)
        if not res.get("ok"):
            return None, {}
        pin = (res.get("result") or {}).get("pinned_message") or {}
        doc = pin.get("document") or {}
        if doc.get("file_name") != BACKUP_FILENAME:
            return None, {}          # not our backup — don't touch it
        return pin.get("message_id"), self.download_json(doc.get("file_id"))

    def get_latest_backup(self, admin):
        """Return (message_id, data, legacy_pinned) of the latest backup."""
        file_id, msg_id = self.get_backup_ref(admin)
        if file_id:
            return msg_id, self.download_json(file_id), False
        msg_id, data = self.get_legacy_pinned_backup(admin)
        return msg_id, data, bool(msg_id)

    def run_backup(self, reason=""):
        """Merge latest backup + current users → ONE unpinned file per admin DM."""
        if not ADMIN_IDS:
            return
        with self.lock:
            current = self.load_users()
            for admin in sorted(ADMIN_IDS):
                old_msg_id, old_data, legacy = self.get_latest_backup(admin)
                merged = merge_users(old_data, current)
                caption = (f"💾 Users backup (@{self.username}) — {len(merged)} user(s)"
                           + (f" · {reason}" if reason else ""))
                res = self.send_document_json(admin, BACKUP_FILENAME, merged, caption)
                if not res.get("ok"):
                    self.log(f"[backup] failed for {admin}: {res.get('description')}")
                    continue
                result = res.get("result") or {}
                new_msg = result.get("message_id")
                new_file = (result.get("document") or {}).get("file_id")
                if new_file and new_msg:
                    self.set_backup_ref(admin, new_file, new_msg)
                if old_msg_id and old_msg_id != new_msg:
                    if legacy:
                        self.api_call("unpinChatMessage", chat_id=admin,
                                      message_id=old_msg_id)
                    self.api_call("deleteMessage", chat_id=admin, message_id=old_msg_id)
                if merged != current:
                    self.save_users(merge_users(merged, self.load_users()))
                self.log(f"[backup] {admin}: {len(merged)} user(s) ({reason or 'auto'})")

    def restore_from_backup(self):
        """On startup, bring back users from the latest backup (redeploys wipe data)."""
        if not ADMIN_IDS:
            return
        _, old, legacy = self.get_latest_backup(sorted(ADMIN_IDS)[0])
        if old:
            merged = merge_users(old, self.load_users())
            if merged != self.load_users():
                self.save_users(merged)
                self.log(f"[backup] restored {len(merged)} user(s) from backup")
        if legacy:
            # move the old pinned backup to the new unpinned system right away
            self.run_backup(reason="migrated, unpinned")

    # ── broadcast ───────────────────────────────────────────────────────────

    def stage_confirm(self, chat_id, from_chat_id, message_id):
        """Ask the admin: ✅ Send / 📌 Send+Pin / ❌ Cancel."""
        old = self.pending_confirm.get(chat_id)
        if old and old.get("prompt_id"):
            self.edit_msg(chat_id, old["prompt_id"], "⚠️ Replaced by a newer message.")
        total = len(self.load_users())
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
        res = self.reply(chat_id, text, markup=markup)
        self.pending_confirm[chat_id] = {
            "prompt_id": (res.get("result") or {}).get("message_id"),
            "message_id": message_id,
            "from_chat_id": from_chat_id,
        }

    def broadcast_message(self, admin_chat_id, from_chat_id, message_id, pin=False):
        """Copy one of the admin's messages to every user, then report + panel."""
        users = self.load_users()
        if not users:
            self.reply(admin_chat_id, "Nobody to send to yet. 🙂")
            self.send_panel(admin_chat_id)
            return

        sent = pinned = failed = 0
        dead = []
        for uid in sorted(users.keys()):
            res = self.deliver(
                "copyMessage",
                chat_id=uid,
                from_chat_id=from_chat_id,
                message_id=message_id,
            )
            if res.get("ok"):
                sent += 1
                if pin:
                    new_id = (res.get("result") or {}).get("message_id")
                    if new_id and self.api_call("pinChatMessage", chat_id=uid,
                                                message_id=new_id,
                                                disable_notification=True).get("ok"):
                        pinned += 1
            else:
                desc = (res.get("description") or "").lower()
                if any(k in desc for k in ("blocked", "chat not found", "deactivated",
                                           "initiated", "kicked")):
                    dead.append(uid)   # unreachable user — drop them
                else:
                    failed += 1
            time.sleep(SEND_DELAY)

        if dead:
            with self.lock:
                users = self.load_users()
                for uid in dead:
                    users.pop(uid, None)
                self.save_users(users)
        report = f"📢 Broadcast sent to <b>{sent}</b> user(s)."
        if pin:
            report += f"\n📌 Pinned in <b>{pinned}</b> chat(s)."
        if failed:
            report += f"\n⚠️ {failed} failed (kept for next time)."
        if dead:
            report += f"\n🗑 Removed {len(dead)} user(s) who blocked the bot."
        self.reply(admin_chat_id, report)
        self.send_panel(admin_chat_id)
        self.log(f"[broadcast] sent={sent} pinned={pinned} failed={failed} removed={len(dead)}")

    def start_broadcast(self, chat_id, info, pin):
        if info.get("prompt_id"):
            self.api_call("deleteMessage", chat_id=chat_id, message_id=info["prompt_id"])
        threading.Thread(
            target=self.broadcast_message,
            args=(chat_id, info.get("from_chat_id") or chat_id, info["message_id"]),
            kwargs={"pin": pin},
            daemon=True,
        ).start()

    # ── message / callback handling ─────────────────────────────────────────

    def handle_callback(self, cbq):
        """Button presses from the admin panel."""
        data = cbq.get("data") or ""
        msg = cbq.get("message") or {}
        chat_id = msg.get("chat", {}).get("id")
        message_id = msg.get("message_id")
        user_id = cbq.get("from", {}).get("id")

        if user_id not in ADMIN_IDS or chat_id is None:
            self.api_call("answerCallbackQuery", callback_query_id=cbq.get("id", ""),
                          text="Admin only 🔒")
            return
        toast = "✅ Backup sent to DM" if data == "backup" else ""
        self.api_call("answerCallbackQuery", callback_query_id=cbq.get("id", ""),
                      **({"text": toast} if toast else {}))

        if data == "broadcast":
            self.pending_broadcast.add(chat_id)
            self.edit_msg(chat_id, message_id, self.broadcast_prompt_text(),
                          self.cancel_markup())

        elif data in ("cancel", "panel"):
            self.pending_broadcast.discard(chat_id)
            self.edit_msg(chat_id, message_id, self.panel_text(), self.panel_markup())

        elif data == "backup":
            self.run_backup(reason="manual")

        elif data.startswith("stats:"):
            try:
                page = int(data.split(":", 1)[1])
            except ValueError:
                page = 1
            text, page, pages = self.stats_view(page)
            self.edit_msg(chat_id, message_id, text, self.stats_markup(page, pages))

        elif data in ("bc_send", "bc_pin"):
            info = self.pending_confirm.pop(chat_id, None)
            if info:
                self.start_broadcast(chat_id, info, pin=(data == "bc_pin"))

        elif data == "bc_cancel":
            info = self.pending_confirm.pop(chat_id, None)
            if info:
                self.edit_msg(chat_id, info.get("prompt_id"), "❌ Broadcast cancelled.")

    def handle_update(self, upd):
        if "callback_query" in upd:
            self.handle_callback(upd["callback_query"])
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
                self.send_panel(chat_id)
                return

            if cmd == "/backup":
                self.run_backup(reason="manual")
                return

            if cmd == "/bridge":
                if self.webhook_mode:
                    status = ("🔁 <b>Bridge ON</b>\nEvery update is handled here AND "
                              f"forwarded to:\n<code>{esc(self.forward_url or '—')}</code>")
                else:
                    status = "🔁 Bridge OFF — this bot uses normal polling."
                self.reply(chat_id, status)
                return

            if cmd == "/stats":
                try:
                    page = max(1, int(arg)) if arg else 1
                except ValueError:
                    page = 1
                text_out, page, pages = self.stats_view(page)
                self.reply(chat_id, text_out, markup=self.stats_markup(page, pages))
                return

            if cmd == "/broadcast":
                answered = msg.get("reply_to_message")
                if answered:
                    self.stage_confirm(chat_id, answered["chat"]["id"],
                                       answered["message_id"])
                else:
                    self.pending_broadcast.add(chat_id)
                    self.reply(chat_id, self.broadcast_prompt_text(),
                               markup=self.cancel_markup())
                return

            if chat_id in self.pending_broadcast:
                # broadcast mode: stage this message for confirmation
                self.pending_broadcast.discard(chat_id)
                self.stage_confirm(chat_id, chat_id, msg["message_id"])
                return

            if chat_id in self.pending_confirm:
                # a newer message replaces the staged one
                self.stage_confirm(chat_id, chat_id, msg["message_id"])
                return

            # any other admin text/command → just show the panel
            self.send_panel(chat_id)
            return

        # ── everyone else: random funny dead reply (+ remember them) ──
        if chat.get("type") == "private":
            self.track_user(chat_id, sender)
        self.reply(chat_id, self.dead_reply_text(chat_id))

    # ── lifecycle ───────────────────────────────────────────────────────────

    def login(self):
        me = self.api_call("getMe")
        if not me.get("ok"):
            print("❌ Telegram rejected a token:", me.get("description", "unknown error"),
                  flush=True)
            return False
        self.username = me["result"].get("username", "?")
        self.log("✅ Logged in")
        self.setup_bridge()
        return True

    # ── bridge (bot already attached to another service by webhook) ─────────

    def my_hook_url(self):
        return f"{PUBLIC_URL}/tg/{self.hook_id}"

    def setup_bridge(self):
        """If this bot has a webhook to another service, take the webhook over
        and forward every update to that service too, so both keep running."""
        info = (self.api_call("getWebhookInfo").get("result") or {})
        url = info.get("url") or ""
        env_fwd = (os.environ.get(f"FORWARD_URL_{self.bot_id}") or "").strip()
        admin = sorted(ADMIN_IDS)[0] if ADMIN_IDS else None

        if url and not url.startswith(PUBLIC_URL):
            # attached elsewhere → remember it as the forward target
            self.forward_url = env_fwd or url
            if info.get("allowed_updates"):
                self.allowed_updates = list(info["allowed_updates"])
            if admin:
                self.set_meta(admin, forward_url=self.forward_url)
        elif url.startswith(PUBLIC_URL):
            # already bridged by an earlier deploy → read the saved target
            fwd = env_fwd
            if not fwd and admin:
                m = FWD_RE.search(self.get_meta(admin).get("bridge") or "")
                fwd = m.group(1) if m else ""
            self.forward_url = fwd
            if info.get("allowed_updates"):
                self.allowed_updates = list(info["allowed_updates"])
        elif env_fwd:
            self.forward_url = env_fwd
            self.allowed_updates = None
        else:
            return  # normal polling bot

        params = dict(url=self.my_hook_url(), secret_token=self.hook_secret,
                      max_connections=40)
        if self.allowed_updates:
            params["allowed_updates"] = self.allowed_updates
        res = self.api_call("setWebhook", **params)
        if not res.get("ok"):
            self.log("❌ setWebhook failed:", res.get("description"),
                     "— bridge not active")
            return
        self.webhook_mode = True
        WEBHOOK_BOTS[self.hook_id] = self
        self.log(f"🔁 Bridge ON → forwarding updates to {self.forward_url or '(none)'}")

    def forward_raw(self, body):
        if not self.forward_url:
            return
        # Cloudflare blocks the default "Python-urllib" user agent (error 1010),
        # so present ourselves the way Telegram's webhook does.
        req = urllib.request.Request(
            self.forward_url, data=body,
            headers={"Content-Type": "application/json",
                     "User-Agent": "TelegramBot (like TwitterBot)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                out = r.read()
            # a webhook may answer with a Bot API call in the response body
            try:
                call = json.loads(out.decode("utf-8")) if out else {}
            except Exception:
                call = {}
            if isinstance(call, dict) and call.get("method"):
                method = call.pop("method")
                res = self.api_call(method, **call)
                if not res.get("ok"):
                    self.log("[bridge] inline reply failed:", res.get("description"))
        except urllib.error.HTTPError as e:
            self.log("[bridge] forward got HTTP", e.code)
        except Exception as e:
            self.log("[bridge] forward failed:", e)

    def handle_webhook(self, body):
        threading.Thread(target=self.forward_raw, args=(body,), daemon=True).start()
        try:
            upd = json.loads(body.decode("utf-8"))
        except Exception:
            return
        if not isinstance(upd, dict):
            return
        if "message" in upd or "callback_query" in upd:
            try:
                self.handle_update(upd)
            except Exception as e:
                self.log("Error handling update:", repr(e))

    def run(self):
        try:
            self.restore_from_backup()
        except Exception as e:
            self.log("restore failed:", repr(e))
        if self.webhook_mode:
            return  # updates arrive through the web port
        offset = 0
        while True:
            res = self.api_call(
                "getUpdates",
                offset=offset,
                timeout=POLL_TIMEOUT,
                allowed_updates=["message", "callback_query"],
            )
            if not res.get("ok"):
                self.log("getUpdates failed:", res.get("description"), "— retrying in 3s")
                time.sleep(3)
                continue
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                try:
                    self.handle_update(upd)
                except Exception as e:
                    self.log("Error handling update:", repr(e))


# ── tiny web port (for PaaS health checks) ──────────────────────────────────


def start_web_port():
    """Answer HTTP 200 on PORT so hosting platforms see the app as running."""
    port = int(os.environ.get("PORT", "3000"))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Bot is running\n")

        def do_POST(self):
            parts = self.path.strip("/").split("/")
            bot = WEBHOOK_BOTS.get(parts[1]) if len(parts) == 2 and parts[0] == "tg" else None
            if not bot or self.headers.get("X-Telegram-Bot-Api-Secret-Token") != bot.hook_secret:
                self.send_response(404)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
            threading.Thread(target=bot.handle_webhook, args=(body,), daemon=True).start()

        def log_message(self, *args):  # silence request logging
            pass

    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"🌐 Health check port: {port}", flush=True)
    except Exception as e:
        print("Web port not started:", e, flush=True)


# ── main ─────────────────────────────────────────────────────────────────────


def main():
    if not BOT_TOKENS:
        sys.exit(
            "BOT_TOKEN is not set.\n"
            "Add it as an environment variable (BOT_TOKEN, and BOT_TOKEN_2 for a\n"
            "second bot), or run: BOT_TOKEN=123456:ABC-DEF... python3 bot.py"
        )

    start_web_port()
    bots = []
    for i, token in enumerate(BOT_TOKENS):
        bot_id = token.split(":", 1)[0]
        # first bot keeps the original file name so existing data carries over
        users_file = USERS_FILE if i == 0 else f"users_{bot_id}.json"
        bot = Bot(token, users_file)
        if bot.login():
            bots.append(bot)
    if not bots:
        sys.exit("No bot could log in — check the tokens.")

    if ADMIN_IDS:
        print("👑 Admins:", ", ".join(str(a) for a in sorted(ADMIN_IDS)), flush=True)

    threads = []
    for bot in bots:
        t = threading.Thread(target=bot.run, name=bot.username, daemon=True)
        t.start()
        threads.append(t)
    print(f"▶️  {len(bots)} bot(s) running — press Ctrl+C to stop.\n", flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n👋 Stopped.")
