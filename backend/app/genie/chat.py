"""Runs one Genie turn for a saved chat and stores it in Supabase. Used by text chat (web) and voice (LiveKit)."""
import asyncio
import json
import uuid
from datetime import timedelta
from typing import Awaitable, Callable

import anyio
from fastapi import HTTPException

from app.auth import accounts
from app.core.db import db
from app.genie.agent import run_turn, summary
from app.core.security import now

DEFAULT_TITLE = "New chat"
_locks: dict[str, asyncio.Lock] = {}   # one answer at a time per chat (per process)


def get_thread(user_id: int, thread_id: str) -> dict:
    """The user's own chat, or 404. Other users' chats look the same as missing ones."""
    try:
        uuid.UUID(str(thread_id))
    except ValueError:
        raise HTTPException(404, "chat not found")
    rows = db.table("chat_threads").select("*").eq("id", thread_id).eq("user_id", user_id).execute().data
    if not rows:
        raise HTTPException(404, "chat not found")
    return rows[0]


def new_thread(user_id: int) -> dict:
    return db.table("chat_threads").insert({"user_id": user_id}).execute().data[0]


def busy(thread_id: str) -> bool:
    lock = _locks.get(thread_id)
    return bool(lock and lock.locked())


def ui_trace(trace: list[dict]) -> list[dict]:
    """Tool rows as the page shows them. Very large results are not stored."""
    rows = []
    for t in trace:
        result = t.get("result") if t.get("ok") else {"error": t.get("error")}
        if len(json.dumps(result, default=str)) > 6000:
            result = {"note": "large result not saved"}
        rows.append({"name": t["name"], "ok": t["ok"], "args": t.get("args") or {}, "result": result,
                     "summary": summary(t["name"], t["ok"], t.get("result"), t.get("error") or "")})
    return rows


def _save(thread: dict, user_id: int, title: str, reply: str, trace: list[dict], state: dict | None) -> None:
    order_id = next((t["result"]["order_id"] for t in trace if t["name"] == "place_order" and t["ok"]), None)
    db.table("chat_messages").insert({"thread_id": thread["id"], "user_id": user_id, "role": "assistant",
                                      "content": reply, "trace": ui_trace(trace), "order_id": order_id}).execute()
    update = {"title": title, "updated_at": now().isoformat()}
    if state is not None:
        update["state"] = state
    db.table("chat_threads").update(update).eq("id", thread["id"]).execute()


async def run_and_save(user_id: int, thread_id: str, text: str, emit: Callable[[dict], Awaitable[None]],
                       voice: bool = False) -> dict | None:
    """Loads the chat's latest state, runs the turn, saves both messages and the new state."""
    async with _locks.setdefault(thread_id, asyncio.Lock()):
        thread = await anyio.to_thread.run_sync(get_thread, user_id, thread_id)
        title = thread["title"] if thread["title"] != DEFAULT_TITLE else (text.strip()[:60] or DEFAULT_TITLE)
        await anyio.to_thread.run_sync(lambda: db.table("chat_messages").insert({
            "thread_id": thread["id"], "user_id": user_id, "role": "user", "content": text}).execute())
        # A short-lived token: Genie reaches /mcp exactly like Claude or Cursor would.
        token = await anyio.to_thread.run_sync(
            lambda: accounts.issue_token(user_id, "genie", "genie", timedelta(minutes=15)))
        try:
            result = await run_turn(token, thread["state"], text, emit, voice=voice)
            await anyio.to_thread.run_sync(_save, thread, user_id, title, result["reply"], result["trace"],
                                           result["state"])
            return result
        except Exception as exc:
            message = f"Sorry, Genie had a problem ({type(exc).__name__}). Please try again."
            await emit({"type": "error", "message": message})
            await anyio.to_thread.run_sync(_save, thread, user_id, title, message, [], None)
            return None
        finally:
            await anyio.to_thread.run_sync(accounts.revoke_bearer, token)
