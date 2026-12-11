"""One-time Telegram setup: verify the bot token, discover your chat id, send a test alert.

    .venv/bin/python -m monitor.setup_telegram

Reads TELEGRAM_BOT_TOKEN from .env (or the environment), waits for you to message the bot,
appends TELEGRAM_CHAT_ID to .env, then sends a test alert with an Acknowledge button and
waits for you to tap it. Never prints the token.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Optional

from curl_cffi import requests as curl_requests

from .envfile import load_env_file

ENV_PATH = Path(".env")


class Bot:
    def __init__(self, token: str):
        self.token = token
        self.session = curl_requests.Session()

    def call(self, method: str, http_timeout: float = 20, **payload) -> dict:
        try:
            resp = self.session.post(
                f"https://api.telegram.org/bot{self.token}/{method}", json=payload, timeout=http_timeout
            )
            return resp.json()
        except Exception as exc:
            return {"ok": False, "description": f"{type(exc).__name__}"}

    def updates(self, offset: Optional[int], wait: int) -> list:
        payload = {"timeout": wait, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        body = self.call("getUpdates", http_timeout=wait + 15, **payload)
        if not body.get("ok"):
            print(f"  getUpdates error: {body.get('error_code')} {body.get('description')}")
            time.sleep(3)
            return []
        return body.get("result") or []


def wait_for(bot: Bot, seconds: int, match) -> Optional[dict]:
    """Long-poll until match(update) is truthy; confirms every update it sees."""
    offset = None
    deadline = time.time() + seconds
    while time.time() < deadline:
        for upd in bot.updates(offset, int(min(30, max(1, deadline - time.time())))):
            offset = upd["update_id"] + 1
            if match(upd):
                bot.updates(offset, 0)  # confirm, so the monitor never reprocesses it
                return upd
    if offset is not None:
        bot.updates(offset, 0)
    return None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--wait", type=int, default=300, help="seconds to wait for each step (default 300)")
    args = p.parse_args(argv)

    env = load_env_file(ENV_PATH)
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("TELEGRAM_BOT_TOKEN not found in .env — see README 'Setup' step 1.")
        return 2
    bot = Bot(token)
    me = bot.call("getMe")
    if not me.get("ok"):
        print(f"✗ Token rejected by Telegram ({me.get('error_code')} {me.get('description')}). Re-create .env.")
        return 2
    username = me["result"]["username"]
    print(f"✓ Token valid — bot is @{username}")
    bot.call("deleteWebhook")

    chat_id = env.get("TELEGRAM_CHAT_ID", "").strip()
    if not chat_id:
        print(f"\n→ Open https://t.me/{username} in Telegram, tap START (or send 'hi').")
        print(f"  Waiting up to {args.wait}s for your message…")
        upd = wait_for(bot, args.wait, lambda u: (u.get("message") or {}).get("chat", {}).get("id"))
        if not upd:
            print("✗ No message received. Make sure you messaged exactly @" + username + ", then re-run.")
            return 1
        chat = upd["message"]["chat"]
        chat_id = str(chat["id"])
        with ENV_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"TELEGRAM_CHAT_ID={chat_id}\n")
        who = chat.get("first_name") or chat.get("title") or chat.get("type")
        print(f"✓ Found chat {chat_id} ({who}) — saved TELEGRAM_CHAT_ID to .env")
    else:
        print(f"✓ Using TELEGRAM_CHAT_ID={chat_id} from .env")

    sent = bot.call(
        "sendMessage",
        chat_id=chat_id,
        parse_mode="HTML",
        text=(
            "🧪 <b>Test alert</b> from your Doomsday ticket monitor.\n"
            "Real alerts look like this and arrive with sound.\n\n"
            "Tap <b>✅ Acknowledge</b> below to confirm buttons work."
        ),
        reply_markup={"inline_keyboard": [
            [{"text": "🎟 District: PVR Nexus", "url": "https://www.district.in/movies/pvr-nexus-formerly-forum-koramangala-bengaluru-CD1022297"}],
            [{"text": "✅ Acknowledge", "callback_data": "ack:test"}],
        ]},
    )
    if not sent.get("ok"):
        print(f"✗ sendMessage failed: {sent.get('error_code')} {sent.get('description')}")
        return 1
    print("✓ Test alert sent — tap ✅ Acknowledge in Telegram…")
    upd = wait_for(bot, args.wait, lambda u: (u.get("callback_query") or {}).get("data") == "ack:test")
    if not upd:
        print("✗ No button tap received (alerts still work; acknowledgements may not).")
        return 1
    bot.call("answerCallbackQuery", callback_query_id=upd["callback_query"]["id"], text="Acknowledged ✅")
    bot.call("sendMessage", chat_id=chat_id, text="✅ Setup complete. You'll be alerted here when tickets open.")
    print("✓ Acknowledge works. Setup complete.")
    print("\nNext: add the two values in .env as GitHub repo secrets (README 'Setup' step 3).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
