"""Twiggy backend. Run from the backend folder: uvicorn app.main:app --port 8000"""
import asyncio
import contextlib
import logging
from pathlib import Path

import anyio
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.auth import accounts
from app.web import api
from app.commerce import service as commerce
from app.genie import routes as genie_web
from app.web import pages as web
from app.commerce.guardrails import Refused
from app.mcp_tools.server import mcp, mcp_app
from app.auth.profiles import Profile, ProfileError, get_profile

log = logging.getLogger("twiggy")


async def simulator():
    """Moves every active order along PLACED -> ... -> DELIVERED (G3 pushes the events to Genie)."""
    while True:
        try:
            await anyio.to_thread.run_sync(commerce.advance_all)
        except Exception:
            log.exception("order simulator tick failed")
        await asyncio.sleep(3)


@contextlib.asynccontextmanager
async def lifespan(_):
    task = asyncio.create_task(simulator())
    async with mcp.session_manager.run():
        yield
    task.cancel()


app = FastAPI(title="Twiggy Commerce API", lifespan=lifespan,
              description="Commerce API for Twiggy. The same rules back the MCP server at /mcp.")


@app.exception_handler(Refused)
@app.exception_handler(ProfileError)
def refused(_: Request, exc: Exception):
    return JSONResponse({"error": str(exc)}, status_code=400)


app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
app.include_router(web.router)
app.include_router(api.router)
app.include_router(genie_web.router)


class TokenOut(BaseModel):
    token: str


class Me(BaseModel):
    user_id: int
    display_name: str
    email: str | None
    profile: Profile


@app.get("/health", tags=["meta"])
def health():
    accounts.db.table("restaurants").select("id").limit(1).execute()
    return {"ok": True}


@app.post("/api/eval/token", response_model=TokenOut, tags=["eval"])
def eval_token(profile: Profile):
    """Organisers' contract: a fresh user with this profile; the token works as the /mcp bearer token."""
    return {"token": accounts.create_eval_user(profile)}


@app.get("/api/me", response_model=Me, tags=["meta"])
def me(user_id: int = Depends(api.api_user)):
    user = accounts.get_user(user_id)
    return {"user_id": user_id, "display_name": user["display_name"], "email": user["email"],
            "profile": get_profile(user_id)}


@app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
def protected_resource_root():
    """Some clients look for this at the root as well as under /mcp (RFC 9728)."""
    from app.core.config import PUBLIC_URL
    from app.auth.oauth import SCOPES
    return JSONResponse({"resource": f"{PUBLIC_URL}/mcp", "authorization_servers": [f"{PUBLIC_URL}/"],
                         "scopes_supported": SCOPES, "bearer_methods_supported": ["header"]},
                        headers={"Access-Control-Allow-Origin": "*"})


app.mount("/", mcp_app)  # /mcp, /authorize, /token, /register, /revoke, /.well-known/*; keep last
