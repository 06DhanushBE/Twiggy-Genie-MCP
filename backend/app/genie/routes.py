"""Genie web app: chat page, chat history (Supabase), streaming chat (G1) and live order events (G3) over SSE."""
import asyncio
import json
import secrets
import uuid
from datetime import timedelta

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from livekit import api as lk
from pydantic import BaseModel, Field

from app.auth import accounts
from app.commerce import service as commerce
from app.genie import chat as genie_chat
from app.core.config import LIVEKIT_API_KEY, LIVEKIT_API_SECRET, LIVEKIT_URL, VOICE_AGENT_NAME
from app.core.db import db
from app.genie.chat import get_thread as _thread, new_thread as _new_thread
from app.auth.profiles import get_profile
from app.core.security import parse_time
from app.web.pages import CSRF_COOKIE, SESSION_COOKIE, go, render

router = APIRouter(include_in_schema=False)
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def _user(request: Request, write: bool = False) -> dict:
    user = accounts.session_user(request.cookies.get(SESSION_COOKIE))
    if not user:
        raise HTTPException(401, "log in first")
    if write:
        sent, cookie = request.headers.get("x-csrf", ""), request.cookies.get(CSRF_COOKIE, "")
        if not cookie or not secrets.compare_digest(sent, cookie):
            raise HTTPException(403, "missing X-CSRF header")
    return user


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


# ---------- chat threads ----------

@router.get("/genie")
def genie_page(request: Request):
    user = accounts.session_user(request.cookies.get(SESSION_COOKIE))
    if not user:
        return go("/login?next=/genie")
    profile = get_profile(user["id"])
    if not profile:
        return go("/profile/setup?next=/genie")
    return render(request, "genie.html", user=user, profile=profile)


@router.get("/genie/api/threads")
def list_threads(request: Request):
    user = _user(request)
    rows = (db.table("chat_threads").select("id,title,updated_at").eq("user_id", user["id"])
            .order("updated_at", desc=True).limit(50).execute().data)
    return {"threads": rows}


@router.get("/genie/api/threads/{thread_id}")
def get_thread(thread_id: str, request: Request):
    user = _user(request)
    thread = _thread(user["id"], thread_id)
    messages = (db.table("chat_messages").select("role,content,trace,order_id,created_at")
                .eq("thread_id", thread["id"]).order("id").execute().data)
    items = [{"kind": m["role"], "content": m["content"], "trace": m["trace"], "at": parse_time(m["created_at"])}
             for m in messages]
    # Status cards for orders placed in this chat, shown after the reply that placed them.
    placed_at = {m["order_id"]: parse_time(m["created_at"]) for m in messages if m["order_id"]}
    if placed_at:
        for e in (db.table("order_events").select("*").in_("order_id", list(placed_at)).eq("user_id", user["id"])
                  .order("id").execute().data):
            items.append({"kind": "status", "status": e["status"], "order_id": e["order_id"], "content": e["message"],
                          "at": max(parse_time(e["at"]), placed_at[e["order_id"]])})
    items.sort(key=lambda x: (x["at"], x["kind"] == "status"))
    return {"id": thread["id"], "title": thread["title"], "items": items,
            "awaiting_confirmation": bool((thread["state"] or {}).get("preview")),
            "busy": genie_chat.busy(thread["id"])}   # True while Genie is still answering in this chat


@router.delete("/genie/api/threads/{thread_id}")
def delete_thread(thread_id: str, request: Request):
    user = _user(request, write=True)
    db.table("chat_threads").delete().eq("id", _thread(user["id"], thread_id)["id"]).execute()
    return {"ok": True}


# ---------- streaming chat ----------

class ChatIn(BaseModel):
    thread_id: str | None = Field(None, max_length=64, description="Omit to start a new chat")
    message: str = Field(min_length=1, max_length=2000)


@router.post("/genie/api/chat")
async def chat(body: ChatIn, request: Request):
    user = await anyio.to_thread.run_sync(lambda: _user(request, write=True))
    uid = user["id"]
    thread = await anyio.to_thread.run_sync(
        lambda: _thread(uid, body.thread_id) if body.thread_id else _new_thread(uid))
    if genie_chat.busy(thread["id"]):
        raise HTTPException(409, "Genie is still answering in this chat.")
    queue: asyncio.Queue = asyncio.Queue()
    await queue.put({"type": "thread", "thread_id": thread["id"]})

    async def worker():
        try:
            await genie_chat.run_and_save(uid, thread["id"], body.message, queue.put)
        finally:
            await queue.put(None)

    # The worker is not tied to the browser connection: if the page reloads mid-answer, the reply is still saved.
    asyncio.create_task(worker())

    async def stream():
        while (event := await queue.get()) is not None:
            yield _sse(event)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)


# ---------- real-time voice (LiveKit) ----------

class VoiceIn(BaseModel):
    thread_id: str | None = Field(None, max_length=64)


@router.post("/genie/api/voice/token")
def voice_token(body: VoiceIn, request: Request):
    """A LiveKit room token for this user and chat. The room config dispatches the Genie voice agent.

    LiveKit signs the token with our API secret, so the user can't change the user or chat id in the
    dispatch metadata. The agent worker reads them and talks to /mcp with its own short-lived token."""
    if not (LIVEKIT_URL and LIVEKIT_API_KEY and LIVEKIT_API_SECRET):
        raise HTTPException(503, "Voice is not configured (LIVEKIT_* in .env).")
    user = _user(request, write=True)
    thread = _thread(user["id"], body.thread_id) if body.thread_id else _new_thread(user["id"])
    room = f"genie-{user['id']}-{secrets.token_hex(6)}"
    meta = json.dumps({"user_id": user["id"], "thread_id": thread["id"]})
    token = (lk.AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
             .with_identity(f"user-{user['id']}").with_name(user["display_name"] or "Twiggy user")
             .with_ttl(timedelta(minutes=30))
             .with_grants(lk.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True,
                                         can_publish_data=True))
             .with_room_config(lk.RoomConfiguration(
                 agents=[lk.RoomAgentDispatch(agent_name=VOICE_AGENT_NAME, metadata=meta)]))
             .to_jwt())
    return {"url": LIVEKIT_URL, "token": token, "room": room, "thread_id": thread["id"]}


# ---------- live order tracking ----------

@router.get("/genie/api/events")
async def order_events(request: Request):
    """Pushes order status changes (PLACED ... DELIVERED) for this user's orders."""
    user = await anyio.to_thread.run_sync(lambda: _user(request))

    def latest_id() -> int:
        rows = db.table("order_events").select("id").eq("user_id", user["id"]).order("id", desc=True).limit(1) \
            .execute().data
        return rows[0]["id"] if rows else 0

    def poll(after: int) -> list[dict]:
        for o in db.table("orders").select("*").eq("user_id", user["id"]).in_("status", commerce.ACTIVE).execute().data:
            commerce.advance(o)
        return db.table("order_events").select("*").eq("user_id", user["id"]).gt("id", after).order("id") \
            .execute().data

    # Modal ends any web request after 150 s, so the stream closes itself every 2 minutes. The browser's
    # EventSource reconnects (after `retry` ms) and sends Last-Event-ID, so it resumes exactly where it left off.
    resume = request.headers.get("last-event-id", "")

    async def stream():
        after = int(resume) if resume.isdigit() else await anyio.to_thread.run_sync(latest_id)
        yield "retry: 1000\n: connected\n\n"
        started = asyncio.get_running_loop().time()
        while not await request.is_disconnected() and asyncio.get_running_loop().time() - started < 120:
            for e in await anyio.to_thread.run_sync(poll, after):
                after = e["id"]
                yield f"id: {e['id']}\n" + _sse({"type": "order_event", "order_id": e["order_id"],
                                                 "status": e["status"], "message": e["message"], "at": e["at"]})
            yield ": ping\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)
