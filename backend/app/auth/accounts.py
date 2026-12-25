"""Accounts: signup, email codes, login sessions, bearer tokens, password and email changes.

Every account-changing action needs something only the owner has: the current password,
access to the account's inbox, or both. See ARCHITECTURE.md section 3.3.
"""
import time
from collections import defaultdict
from datetime import timedelta

from postgrest.exceptions import APIError

from app.core import mail
from app.core.config import PUBLIC_URL
from app.core.db import db
from app.auth.profiles import Profile, save_profile
from app.core.security import hash_password, hmac_code, now, parse_time, random_code, random_token, sha, verify_password

CODE_MINUTES = 10
CODE_MAX_ATTEMPTS = 5
CODE_RESEND_SECONDS = 60
CODES_PER_HOUR = 5
SESSION_DAYS = 30
EVAL_TOKEN_DAYS = 7
REVERT_DAYS = 7


class AccountError(Exception):
    """A refusal with a message that is safe to show the user."""


# ---------- users ----------

def find_user(email: str) -> dict | None:
    rows = db.table("users").select("*").eq("email", email.strip().lower()).execute().data
    return rows[0] if rows else None


def get_user(user_id: int) -> dict:
    return db.table("users").select("*").eq("id", user_id).execute().data[0]


def signup(email: str, password: str, display_name: str) -> None:
    """Creates an unverified account and emails a code. Gives no hint whether the email was already taken."""
    email = email.strip().lower()
    existing = find_user(email)
    if existing and existing["email_verified_at"]:
        mail.send(email, "Someone tried to sign up with your email",
                  "Someone tried to create a Twiggy account with this email address. You already have one.\n"
                  f"If it was you, log in or reset your password at {PUBLIC_URL}/forgot.\n"
                  "If not, you can ignore this email.")
        return
    fields = {"password_hash": hash_password(password), "display_name": display_name.strip()}
    if existing:
        # Unverified leftover. Whoever proves the inbox now owns it, so replace the password.
        db.table("users").update(fields).eq("id", existing["id"]).execute()
        user_id = existing["id"]
    else:
        try:
            user_id = db.table("users").insert({"email": email, **fields}).execute().data[0]["id"]
        except APIError as exc:
            if exc.code == "23505":  # two signups raced; treat as existing
                return
            raise
    send_code(user_id, email, "verify_email")


def create_eval_user(profile: Profile) -> str:
    user_id = db.table("users").insert({"is_eval": True, "display_name": "Eval user"}).execute().data[0]["id"]
    try:
        save_profile(user_id, profile)
    except Exception:
        db.table("users").delete().eq("id", user_id).execute()
        raise
    return issue_token(user_id, "eval", "eval", timedelta(days=EVAL_TOKEN_DAYS))


def set_display_name(user_id: int, name: str) -> None:
    db.table("users").update({"display_name": name.strip()[:60]}).eq("id", user_id).execute()


# ---------- email codes ----------

def send_code(user_id: int, email: str, purpose: str) -> None:
    recent = (db.table("email_codes").select("created_at").eq("email", email).eq("purpose", purpose)
              .gte("created_at", (now() - timedelta(hours=1)).isoformat())
              .order("created_at", desc=True).execute().data)
    if recent and now() - parse_time(recent[0]["created_at"]) < timedelta(seconds=CODE_RESEND_SECONDS):
        raise AccountError("A code was just sent. Wait a minute before asking for another.")
    if len(recent) >= CODES_PER_HOUR:
        raise AccountError("Too many codes requested. Try again in an hour.")
    # Only the newest code works.
    db.table("email_codes").update({"used_at": now().isoformat()}).eq("email", email).eq("purpose", purpose) \
        .is_("used_at", "null").execute()
    code = random_code()
    db.table("email_codes").insert({
        "user_id": user_id, "email": email, "purpose": purpose, "code_hash": hmac_code(purpose, email, code),
        "expires_at": (now() + timedelta(minutes=CODE_MINUTES)).isoformat(),
    }).execute()
    subject, intro = {
        "verify_email": ("Your Twiggy sign-up code", "Use this code to verify your email"),
        "reset_password": ("Your Twiggy password reset code", "Use this code to reset your password"),
        "change_email_old": ("Confirm your Twiggy email change", "Someone asked to change the email on your Twiggy account. Use this code only if it was you"),
        "change_email_new": ("Confirm your new Twiggy email", "Use this code to confirm this as your new Twiggy email"),
    }[purpose]
    mail.send(email, subject, f"{intro}:\n\n    {code}\n\nIt expires in {CODE_MINUTES} minutes. "
                              "Never share it with anyone, including an AI assistant.")


def _match_code(email: str, purpose: str, code: str) -> dict:
    """Finds the live code row if `code` is right. Wrong guesses count against the code."""
    rows = (db.table("email_codes").select("*").eq("email", email).eq("purpose", purpose)
            .is_("used_at", "null").order("created_at", desc=True).limit(1).execute().data)
    if not rows or parse_time(rows[0]["expires_at"]) < now() or rows[0]["attempts"] >= CODE_MAX_ATTEMPTS:
        raise AccountError("That code is wrong or has expired. Ask for a new one.")
    row = rows[0]
    if hmac_code(purpose, email, code.strip()) != row["code_hash"]:
        db.table("email_codes").update({"attempts": row["attempts"] + 1}).eq("id", row["id"]).execute()
        left = CODE_MAX_ATTEMPTS - row["attempts"] - 1
        raise AccountError(f"That code is wrong. {left} tries left." if left else "Too many wrong tries. Ask for a new code.")
    return row


def _consume(row: dict) -> None:
    used = db.table("email_codes").update({"used_at": now().isoformat()}).eq("id", row["id"]) \
        .is_("used_at", "null").execute().data
    if not used:
        raise AccountError("That code was already used.")


def check_code(email: str, purpose: str, code: str) -> int:
    """Consumes a valid code and returns its user id."""
    row = _match_code(email, purpose, code)
    _consume(row)
    return row["user_id"]


def verify_email(email: str, code: str) -> int:
    email = email.strip().lower()
    user_id = check_code(email, "verify_email", code)
    db.table("users").update({"email_verified_at": now().isoformat()}).eq("id", user_id).execute()
    return user_id


# ---------- login ----------

_failures: dict[str, list[float]] = defaultdict(list)  # per-process; fine for one instance
FAIL_LIMIT, FAIL_WINDOW = 10, 15 * 60


def _too_many(key: str) -> bool:
    _failures[key] = [t for t in _failures[key] if time.time() - t < FAIL_WINDOW]
    return len(_failures[key]) >= FAIL_LIMIT


def login(email: str, password: str, ip: str) -> dict:
    """Returns the user. Raises AccountError('verify') if the password is right but the email isn't verified."""
    email = email.strip().lower()
    if _too_many("email:" + email) or _too_many("ip:" + ip):
        raise AccountError("Too many failed logins. Wait 15 minutes or reset your password.")
    user = find_user(email)
    if not verify_password(password, user["password_hash"] if user else None):
        _failures["email:" + email].append(time.time())
        _failures["ip:" + ip].append(time.time())
        raise AccountError("Wrong email or password.")
    _failures.pop("email:" + email, None)
    if not user["email_verified_at"]:
        try:
            send_code(user["id"], email, "verify_email")
        except AccountError:
            pass  # a recent code is still valid
        raise AccountError("verify")
    return user


# ---------- web sessions (cookie) ----------

def create_session(user_id: int) -> str:
    token = random_token()
    db.table("web_sessions").insert({
        "token_hash": sha(token), "user_id": user_id,
        "expires_at": (now() + timedelta(days=SESSION_DAYS)).isoformat(),
    }).execute()
    return token


def session_user(token: str | None) -> dict | None:
    if not token:
        return None
    rows = db.table("web_sessions").select("user_id,expires_at,revoked_at").eq("token_hash", sha(token)).execute().data
    if not rows or rows[0]["revoked_at"] or parse_time(rows[0]["expires_at"]) < now():
        return None
    return get_user(rows[0]["user_id"])


def end_session(token: str) -> None:
    db.table("web_sessions").update({"revoked_at": now().isoformat()}).eq("token_hash", sha(token)).execute()


def revoke_everything(user_id: int, keep_session: str | None = None) -> None:
    """Logs the user out of every browser and disconnects every app (Claude, Cursor, Genie)."""
    stamp = {"revoked_at": now().isoformat()}
    q = db.table("web_sessions").update(stamp).eq("user_id", user_id).is_("revoked_at", "null")
    if keep_session:
        q = q.neq("token_hash", sha(keep_session))
    q.execute()
    db.table("tokens").update(stamp).eq("user_id", user_id).is_("revoked_at", "null").execute()


# ---------- bearer tokens (/mcp, /api) ----------

def issue_token(user_id: int, kind: str, client_id: str, ttl: timedelta, pair_id: str | None = None,
                scopes: list[str] | None = None, resource: str | None = None) -> str:
    token = random_token()
    db.table("tokens").insert({
        "token_hash": sha(token), "user_id": user_id, "kind": kind, "client_id": client_id, "pair_id": pair_id,
        "scopes": scopes or [], "resource": resource, "expires_at": (now() + ttl).isoformat(),
    }).execute()
    return token


def token_row(token: str, kinds: tuple[str, ...]) -> dict | None:
    rows = db.table("tokens").select("*").eq("token_hash", sha(token)).execute().data
    if not rows:
        return None
    row = rows[0]
    if row["kind"] not in kinds or row["revoked_at"] or parse_time(row["expires_at"]) < now():
        return None
    return row


def revoke_bearer(token: str) -> None:
    db.table("tokens").update({"revoked_at": now().isoformat()}).eq("token_hash", sha(token)).execute()


def connected_apps(user_id: int) -> list[dict]:
    rows = (db.table("tokens").select("client_id,created_at").eq("user_id", user_id).eq("kind", "refresh")
            .is_("revoked_at", "null").gte("expires_at", now().isoformat()).execute().data)
    ids = sorted({r["client_id"] for r in rows})
    clients = db.table("oauth_clients").select("client_id,info").in_("client_id", ids).execute().data if ids else []
    names = {c["client_id"]: c["info"].get("client_name") or "Unnamed app" for c in clients}
    return [{"client_id": i, "name": names.get(i, "Unnamed app"),
             "since": min(r["created_at"] for r in rows if r["client_id"] == i)[:10]} for i in ids]


def disconnect_app(user_id: int, client_id: str) -> None:
    db.table("tokens").update({"revoked_at": now().isoformat()}).eq("user_id", user_id) \
        .eq("client_id", client_id).is_("revoked_at", "null").execute()


# ---------- password ----------

def _set_password(user_id: int, password: str) -> None:
    db.table("users").update({"password_hash": hash_password(password),
                              "password_changed_at": now().isoformat()}).eq("id", user_id).execute()


def start_password_reset(email: str) -> None:
    """Always looks the same to the caller, so it can't be used to discover accounts."""
    email = email.strip().lower()
    user = find_user(email)
    if user:
        try:
            send_code(user["id"], email, "reset_password")
        except AccountError:
            pass


def reset_password(email: str, code: str, new_password: str) -> None:
    email = email.strip().lower()
    user_id = check_code(email, "reset_password", code)
    _set_password(user_id, new_password)
    db.table("users").update({"email_verified_at": now().isoformat()}).eq("id", user_id) \
        .is_("email_verified_at", "null").execute()  # the code proved the inbox
    revoke_everything(user_id)
    mail.send(email, "Your Twiggy password was reset",
              "Your password was reset and every device and connected app was signed out.\n"
              f"If this wasn't you, reset it again now at {PUBLIC_URL}/forgot.")


def change_password(user_id: int, current: str, new_password: str, keep_session: str) -> None:
    user = get_user(user_id)
    if not verify_password(current, user["password_hash"]):
        raise AccountError("Your current password is wrong.")
    _set_password(user_id, new_password)
    revoke_everything(user_id, keep_session=keep_session)
    mail.send(user["email"], "Your Twiggy password was changed",
              "Your password was changed. Other devices and connected apps were signed out.\n"
              f"If this wasn't you, reset it now at {PUBLIC_URL}/forgot.")


# ---------- email change ----------

def start_email_change(user_id: int, current_password: str, new_email: str) -> None:
    user = get_user(user_id)
    new_email = new_email.strip().lower()
    if not verify_password(current_password, user["password_hash"]):
        raise AccountError("Your current password is wrong.")
    if new_email == user["email"]:
        raise AccountError("That is already your email.")
    if find_user(new_email):
        raise AccountError("That email can't be used.")
    send_code(user_id, user["email"], "change_email_old")
    send_code(user_id, new_email, "change_email_new")


def confirm_email_change(user_id: int, new_email: str, old_code: str, new_code: str, keep_session: str) -> None:
    user = get_user(user_id)
    old_email, new_email = user["email"], new_email.strip().lower()
    old_row = _match_code(old_email, "change_email_old", old_code)
    new_row = _match_code(new_email, "change_email_new", new_code)
    if old_row["user_id"] != user_id or new_row["user_id"] != user_id:
        raise AccountError("That code is wrong or has expired.")
    _consume(old_row)
    _consume(new_row)
    try:
        db.table("users").update({"email": new_email}).eq("id", user_id).execute()
    except APIError as exc:
        if exc.code == "23505":
            raise AccountError("That email can't be used.")
        raise
    revoke_everything(user_id, keep_session=keep_session)
    revert = random_token()
    db.table("email_reverts").insert({
        "token_hash": sha(revert), "user_id": user_id, "old_email": old_email, "new_email": new_email,
        "expires_at": (now() + timedelta(days=REVERT_DAYS)).isoformat(),
    }).execute()
    mail.send(old_email, "Your Twiggy email was changed",
              f"The email on your Twiggy account was changed to {new_email}.\n"
              f"If this wasn't you, open this link within {REVERT_DAYS} days to undo it and lock the account:\n"
              f"{PUBLIC_URL}/email/revert?token={revert}")
    mail.send(new_email, "This is now your Twiggy email", "Your Twiggy account now uses this email address.")


def revert_email_change(token: str) -> str:
    rows = db.table("email_reverts").select("*").eq("token_hash", sha(token)).is_("used_at", "null").execute().data
    if not rows or parse_time(rows[0]["expires_at"]) < now():
        raise AccountError("This link is invalid or has expired.")
    row = rows[0]
    db.table("email_reverts").update({"used_at": now().isoformat()}).eq("token_hash", row["token_hash"]).execute()
    if find_user(row["old_email"]):
        raise AccountError("The old email is in use by another account. Contact support.")
    # Restore the email, and make the password unusable: whoever changed the email knew it.
    db.table("users").update({"email": row["old_email"], "password_hash": hash_password(random_token()),
                              "password_changed_at": now().isoformat()}).eq("id", row["user_id"]).execute()
    revoke_everything(row["user_id"])
    return row["old_email"]
