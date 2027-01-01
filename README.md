# Telegram Broadcast Bot (dead-bot redirect)

A Telegram bot that:

- 📵 **Replies to every normal user with a fixed message** (any text they send):
  > 💀 This bot is dead.
  > ➡️ Try this bot now: @Filterxguru_bot
- 👑 **Admin-only broadcasting** — the admin (Telegram user ID `5784080317`) can send a message to every user who ever started the bot. Useful to announce the new bot.

No dependencies — pure Python 3 standard library.

## Deploy on Coolify

1. In Coolify: **New Resource → Application** → import this GitHub repo.
2. Coolify auto-detects the Dockerfile.
3. Before deploying, open **Environment Variables** and add:

   | Variable | Value |
   |---|---|
   | `BOT_TOKEN` | your bot token from @BotFather (e.g. `123456:ABC-DEF...`) |
   | `ADMIN_IDS` | *(optional)* defaults to `5784080317` |

4. Deploy. That's it — the bot uses long polling, no webhook/domain needed.

> ⚠️ The bot token is intentionally **not** in this repo — never commit it to a public repo (GitHub's secret scanning will get Telegram to revoke it, and anyone could hijack the bot).

## Admin commands (in the bot's private chat)

| Command | What it does |
|---|---|
| `/broadcast Your text` | Send that text to every subscriber |
| Reply to any message + `/broadcast` | Broadcast that message (photo/video/file, formatting kept) |
| `/stats` | Subscriber count |

Users who blocked the bot are removed from the list automatically. Broadcasts are rate-limited to stay under Telegram's limits.

## Run locally

```bash
BOT_TOKEN=123456:ABC-DEF... python3 bot.py
```

## Persistence

Subscribers are stored in `subscribers.json` inside the container. To keep them across redeploys, add a persistent storage volume mounted at `/app` (or wherever the file lives) in Coolify.
