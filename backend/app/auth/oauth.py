"""OAuth 2.1 storage for MCP clients (Claude, Cursor, MCP Inspector).

The MCP SDK serves discovery, /register, /authorize, /token and /revoke, and checks PKCE and redirect URIs.
This provider stores clients, codes and tokens in Supabase. /authorize sends the user to our own
/oauth/consent page (web.py), which handles login, profile setup and the Allow/Deny choice.
"""
from datetime import timedelta
from urllib.parse import urlparse

import anyio
from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, RefreshToken,
                                      RegistrationError, TokenError, construct_redirect_uri)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from app.auth import accounts
from app.core import mail
from app.core.config import PUBLIC_URL
from app.core.db import db
from app.core.security import now, parse_time, random_token, sha

ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=30)
REQUEST_TTL = timedelta(minutes=15)
CODE_TTL = timedelta(minutes=5)
SCOPES = ["twiggy", "offline_access"]
BEARER_KINDS = ("access", "eval", "genie")


def _epoch(value: str) -> int:
    return int(parse_time(value).timestamp())


def _allowed_redirect(uri: str) -> bool:
    u = urlparse(uri)
    return u.scheme == "https" or (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1"))


# ---------- used by the consent page ----------

def load_request(request_id: str) -> tuple[dict, OAuthClientInformationFull] | None:
    rows = db.table("oauth_requests").select("*").eq("id_hash", sha(request_id)).execute().data
    if not rows or parse_time(rows[0]["expires_at"]) < now():
        return None
    client = _get_client(rows[0]["client_id"])
    return (rows[0], client) if client else None


def approve(request_id: str, user_id: int) -> str:
    """Turns a pending request into a one-time code. Returns the client redirect URL."""
    row, _ = load_request(request_id) or (None, None)
    if not row or not db.table("oauth_requests").delete().eq("id_hash", row["id_hash"]).execute().data:
        raise accounts.AccountError("This sign-in request has expired. Start again from the app.")
    code = random_token()
    db.table("oauth_codes").insert({
        "code_hash": sha(code), "client_id": row["client_id"], "user_id": user_id, "params": row["params"],
        "expires_at": (now() + CODE_TTL).isoformat(),
    }).execute()
    return _redirect(row["params"], code=code)


def deny(request_id: str) -> str:
    row, _ = load_request(request_id) or (None, None)
    if not row:
        raise accounts.AccountError("This sign-in request has expired.")
    db.table("oauth_requests").delete().eq("id_hash", row["id_hash"]).execute()
    return _redirect(row["params"], error="access_denied", error_description="The user declined.")


def _redirect(params: dict, **query: str) -> str:
    return construct_redirect_uri(params["redirect_uri"], state=params.get("state"), **query)


# ---------- sync storage helpers ----------

def _get_client(client_id: str) -> OAuthClientInformationFull | None:
    rows = db.table("oauth_clients").select("info").eq("client_id", client_id).execute().data
    return OAuthClientInformationFull.model_validate(rows[0]["info"]) if rows else None


def _issue_pair(user_id: int, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
    pair = random_token()
    access = accounts.issue_token(user_id, "access", client_id, ACCESS_TTL, pair, scopes, resource)
    refresh = accounts.issue_token(user_id, "refresh", client_id, REFRESH_TTL, pair, scopes, resource)
    return OAuthToken(access_token=access, token_type="Bearer", expires_in=int(ACCESS_TTL.total_seconds()),
                      refresh_token=refresh, scope=" ".join(scopes) or None)


def _revoke_pair(row: dict) -> None:
    q = db.table("tokens").update({"revoked_at": now().isoformat()})
    (q.eq("pair_id", row["pair_id"]) if row["pair_id"] else q.eq("token_hash", row["token_hash"])).execute()


class TwiggyOAuthProvider:
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return await anyio.to_thread.run_sync(_get_client, client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not all(_allowed_redirect(str(u)) for u in client_info.redirect_uris or []):
            raise RegistrationError("invalid_redirect_uri", "redirect URIs must be https, or http on localhost")
        row = {"client_id": client_info.client_id, "info": client_info.model_dump(mode="json", exclude_none=True)}
        await anyio.to_thread.run_sync(lambda: db.table("oauth_clients").insert(row).execute())

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        request_id = random_token()
        row = {
            "id_hash": sha(request_id), "client_id": client.client_id,
            "params": {**params.model_dump(mode="json"), "scopes": params.scopes or []},
            "expires_at": (now() + REQUEST_TTL).isoformat(),
        }
        await anyio.to_thread.run_sync(lambda: db.table("oauth_requests").insert(row).execute())
        return f"{PUBLIC_URL}/oauth/consent?request={request_id}"

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        def load():
            rows = (db.table("oauth_codes").select("*").eq("code_hash", sha(authorization_code))
                    .eq("client_id", client.client_id).is_("used_at", "null").execute().data)
            if not rows:
                return None
            r, p = rows[0], rows[0]["params"]
            return AuthorizationCode(
                code=authorization_code, scopes=p["scopes"], expires_at=parse_time(r["expires_at"]).timestamp(),
                client_id=r["client_id"], code_challenge=p["code_challenge"], redirect_uri=p["redirect_uri"],
                redirect_uri_provided_explicitly=p["redirect_uri_provided_explicitly"], resource=p.get("resource"),
                subject=str(r["user_id"]))
        return await anyio.to_thread.run_sync(load)

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode):
        def exchange():
            used = (db.table("oauth_codes").update({"used_at": now().isoformat()})
                    .eq("code_hash", sha(authorization_code.code)).is_("used_at", "null").execute().data)
            if not used:
                raise TokenError("invalid_grant", "authorization code already used")
            user_id = int(authorization_code.subject)
            user = accounts.get_user(user_id)
            if user["email"]:
                name = client.client_name or "An app"
                mail.send(user["email"], f"{name} was connected to your Twiggy account",
                          f"{name} can now search, manage your cart and place orders you confirm.\n"
                          f"If this wasn't you, disconnect it at {PUBLIC_URL}/account and change your password.")
            return _issue_pair(user_id, client.client_id, authorization_code.scopes, authorization_code.resource)
        return await anyio.to_thread.run_sync(exchange)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        def load():
            row = accounts.token_row(refresh_token, ("refresh",))
            if not row or row["client_id"] != client.client_id:
                return None
            return RefreshToken(token=refresh_token, client_id=row["client_id"], scopes=row["scopes"],
                                expires_at=_epoch(row["expires_at"]), subject=str(row["user_id"]))
        return await anyio.to_thread.run_sync(load)

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]):
        def exchange():
            # Rotate: the old pair stops working. Only one caller can win the update.
            revoked = (db.table("tokens").update({"revoked_at": now().isoformat()})
                       .eq("token_hash", sha(refresh_token.token)).is_("revoked_at", "null").execute().data)
            if not revoked:
                raise TokenError("invalid_grant", "refresh token already used")
            row = revoked[0]
            _revoke_pair(row)
            return _issue_pair(row["user_id"], client.client_id, scopes, row["resource"])
        return await anyio.to_thread.run_sync(exchange)

    async def load_access_token(self, token: str) -> AccessToken | None:
        def load():
            row = accounts.token_row(token, BEARER_KINDS)
            if not row:
                return None
            return AccessToken(token=token, client_id=row["client_id"], scopes=row["scopes"],
                               expires_at=_epoch(row["expires_at"]), resource=row["resource"],
                               subject=str(row["user_id"]))
        return await anyio.to_thread.run_sync(load)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        def revoke():
            rows = db.table("tokens").select("token_hash,pair_id").eq("token_hash", sha(token.token)).execute().data
            if rows:
                _revoke_pair(rows[0])
        await anyio.to_thread.run_sync(revoke)
