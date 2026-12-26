"""Minimal Telegram Bot API client (sendMessage, editMessageText, getUpdates, answerCallbackQuery)."""

from __future__ import annotations

import json
import re
import time
from typing import Callable, List, Optional

from curl_cffi import requests as curl_requests

from .models import Notification


class Telegram:
    def __init__(self, token: str, chat_ids: List[str], dry_run: bool = False, log: Callable[[str], None] = print):
        self.token = token or ""
        self.chat_ids = [c.strip() for c in chat_ids if c.strip()]
        self.dry_run = dry_run
        self.log = log
        self.session = curl_requests.Session()
        self._warned_conflict = False

    @property
    def can_poll(self) -> bool:
        return bool(self.token) and not self.dry_run

    def _scrub(self, text: str) -> str:
        return text.replace(self.token, "***") if self.token else text

    def _call(self, method: str, payload: dict, timeout: float = 20.0) -> dict:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        try:
            resp = self.session.post(url, json=payload, timeout=timeout)
        except Exception as exc:
            raise RuntimeError(self._scrub(f"{type(exc).__name__}: {exc}")[:200]) from None
        try:
            body = resp.json()
        except Exception:
            body = {"ok": False, "description": f"HTTP {resp.status_code}"}
        if not body.get("ok"):
            body.setdefault("error_code", resp.status_code)
        return body

    def send(self, n: Notification, chat_id: Optional[str] = None) -> bool:
        """Send to every configured chat, or only to `chat_id`."""
        if self.dry_run or not self.token:
            plain = re.sub(r"<[^>]+>", "", n.text)
            btns = " | ".join(b["text"] for row in n.buttons for b in row)
            self.log(f"[dry-run {n.kind}{' silent' if n.silent else ''}]\n{plain}" + (f"\n  [{btns}]" if btns else ""))
            return True
        ok_all = True
        for chat in [chat_id] if chat_id else self.chat_ids:
            payload = {
                "chat_id": chat,
                "text": n.text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "disable_notification": n.silent,
            }
            if n.buttons:
                payload["reply_markup"] = {"inline_keyboard": n.buttons}
            ok_all &= self._send_one(payload, n.kind)
        return ok_all

    def edit(self, n: Notification, chat_id: str, message_id: int) -> bool:
        """Replace a message in place (setup screens). False if it can't be edited any more."""
        if not self.can_poll:
            return False
        payload = {
            "chat_id": chat_id, "message_id": message_id, "text": n.text, "parse_mode": "HTML",
            "disable_web_page_preview": True, "reply_markup": {"inline_keyboard": n.buttons},
        }
        try:
            body = self._call("editMessageText", payload)
        except RuntimeError as exc:
            self.log(f"telegram: edit failed: {exc}")
            return False
        return bool(body.get("ok")) or "not modified" in str(body.get("description"))

    def _send_one(self, payload: dict, kind: str) -> bool:
        for attempt in range(3):
            try:
                body = self._call("sendMessage", payload)
            except RuntimeError as exc:
                self.log(f"telegram: send {kind} failed: {exc}")
                time.sleep(2 + attempt * 3)
                continue
            if body.get("ok"):
                return True
            retry = ((body.get("parameters") or {}).get("retry_after"))
            self.log(f"telegram: send {kind} rejected: {body.get('error_code')} {body.get('description')}")
            if retry:
                time.sleep(min(float(retry), 30))
                continue
            if body.get("error_code") == 400 and payload.get("parse_mode"):
                payload = {k: v for k, v in payload.items() if k != "parse_mode"}  # fall back to plain text
                payload["text"] = re.sub(r"<[^>]+>", "", payload["text"])
                continue
            return False
        return False

    def get_updates(self, offset: int, timeout: float) -> List[dict]:
        """Long-poll for updates; doubles as the loop's sleep."""
        if not self.can_poll:
            if timeout > 0:
                time.sleep(timeout)
            return []
        timeout = max(0, int(round(timeout)))
        payload = {"offset": offset, "timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        try:
            body = self._call("getUpdates", payload, timeout=timeout + 15)
        except RuntimeError as exc:
            self.log(f"telegram: getUpdates failed: {exc}")
            time.sleep(min(timeout, 10))
            return []
        if body.get("ok"):
            return list(body.get("result") or [])
        if body.get("error_code") == 409 and not self._warned_conflict:
            self.log("telegram: 409 conflict - a webhook is set or another poller is running (see README)")
            self._warned_conflict = True
        else:
            self.log(f"telegram: getUpdates error {body.get('error_code')} {body.get('description')}")
        time.sleep(min(timeout, 10))
        return []

    def answer_callback(self, callback_id: str, text: str = "Acknowledged ✅") -> None:
        if not self.can_poll:
            return
        try:
            self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})
        except RuntimeError:
            pass  # callbacks older than a few minutes can't be answered; harmless

    def set_commands(self, commands: List[tuple]) -> None:
        """Register the bot's '/' command menu (idempotent; failures are harmless)."""
        if not self.can_poll:
            return
        payload = {"commands": [{"command": c, "description": d} for c, d in commands]}
        try:
            body = self._call("setMyCommands", payload)
            if not body.get("ok"):
                self.log(f"telegram: setMyCommands rejected: {body.get('description')}")
        except RuntimeError as exc:
            self.log(f"telegram: setMyCommands failed: {exc}")


def chat_ids_from_env(value: Optional[str]) -> List[str]:
    if not value:
        return []
    try:
        parsed = json.loads(value)
        if isinstance(parsed, list):
            return [str(x) for x in parsed]
        return [str(parsed)]
    except (json.JSONDecodeError, TypeError):
        return [c for c in re.split(r"[,\s]+", value) if c]
