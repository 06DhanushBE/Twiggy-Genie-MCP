"""Twiggy account pages, shared by Genie and by the OAuth sign-in that Claude/Cursor open.

Forms use a double-submit CSRF token. The login cookie is HttpOnly and SameSite=Lax.
"""
import secrets
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote, urlparse

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from app.auth import accounts
from app.auth import oauth
from app.auth.accounts import AccountError
from app.core.config import COOKIE_SECURE, PUBLIC_URL
from app.auth.profiles import ALLERGENS, CITIES, DIETS, Profile, ProfileError, get_profile, save_profile
from app.core.security import random_token

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).resolve().parents[1] / "templates")
# Cache-buster for CSS/JS links: changes on every server start, so browsers never use a stale stylesheet.
templates.env.globals["v"] = str(int(time.time()))

SESSION_COOKIE, CSRF_COOKIE = "twiggy_session", "twiggy_csrf"
MESSAGES = {
    "verified": "Email verified. Welcome to Twiggy!",
    "reset": "Password reset. Log in with your new password.",
    "reset_sent": "If an account exists for that email, we sent a code to it.",
    "saved": "Saved.",
    "password": "Password changed. Other devices and apps were signed out.",
    "email": "Email changed. Other devices and apps were signed out.",
    "disconnected": "App disconnected.",
    "reverted": "Email change undone and the account locked. Set a new password with Forgot password.",
    "logged_out": "You are logged out.",
}


# ---------- helpers ----------

def render(request: Request, name: str, status: int = 200, **ctx):
    csrf = request.cookies.get(CSRF_COOKIE) or random_token()
    msg = MESSAGES.get(request.query_params.get("msg", ""))
    response = templates.TemplateResponse(request, name, {"csrf": csrf, "msg": msg, **ctx}, status_code=status)
    if request.cookies.get(CSRF_COOKIE) != csrf:
        response.set_cookie(CSRF_COOKIE, csrf, httponly=True, secure=COOKIE_SECURE, samesite="strict")
    return response


def check_csrf(request: Request, token: str) -> None:
    cookie = request.cookies.get(CSRF_COOKIE, "")
    if not cookie or not secrets.compare_digest(cookie, token):
        raise HTTPException(400, "Form expired. Go back, reload the page and try again.")


def go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def safe_next(target: str | None) -> str:
    """Only same-site paths, so `next` can't send users to another site."""
    if target and target.startswith("/") and not target.startswith(("//", "/\\")) and not urlparse(target).netloc:
        return target
    return "/account"


def web_user(request: Request) -> dict | None:
    return accounts.session_user(request.cookies.get(SESSION_COOKIE))


def start_session(user_id: int, target: str) -> RedirectResponse:
    if not get_profile(user_id):
        target = f"/profile/setup?next={quote(target)}"
    response = go(target)
    response.set_cookie(SESSION_COOKIE, accounts.create_session(user_id), max_age=int(timedelta(days=30).total_seconds()),
                        httponly=True, secure=COOKIE_SECURE, samesite="lax")
    return response


def clean_email(raw: str) -> str:
    try:
        return validate_email(raw.strip(), check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        raise AccountError("Enter a valid email address.")


def check_new_password(password: str, confirm: str) -> None:
    if len(password) < 8 or len(password) > 128:
        raise AccountError("Use 8 to 128 characters for the password.")
    if password != confirm:
        raise AccountError("The two passwords don't match.")


def profile_from_form(form) -> Profile:
    allergens = list(form.getlist("allergens")) + [a for a in form.get("other_allergens", "").split(",") if a.strip()]
    lat, lng, budget = form.get("lat", "").strip(), form.get("lng", "").strip(), form.get("budget", "").strip()
    return Profile(diet=form.get("diet", ""), allergens=allergens, city=form.get("city", ""),
                   address=form.get("address", "").strip(), lat=float(lat) if lat else None,
                   lng=float(lng) if lng else None, budget=int(budget) if budget else None)


def profile_errors(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'profile'}: {e['msg'].removeprefix('Value error, ')}"
                     for e in exc.errors())


def profile_ctx(profile: dict | None) -> dict:
    return {"profile": profile or {}, "diets": DIETS, "cities": CITIES, "allergen_options": ALLERGENS}


# ---------- signup, verify, login ----------

MCP_TOOLS = [
    ("search_restaurants", "Find open restaurants and dishes you can safely eat: cuisine, veg, price, rating, spice, ETA."),
    ("get_menu", "One restaurant's menu, already filtered for your diet and allergies."),
    ("add_to_cart / update_cart_item / clear_cart / view_cart", "Build the cart. One restaurant per order."),
    ("set_order_constraints", "Limits for this order only, such as 'no peanuts' or 'under 300'. Can only tighten."),
    ("preview_order", "Final check. Returns a confirmation id, the total, ETA and delivery address."),
    ("place_order", "Places the order with the confirmation id, after you say yes."),
    ("track_order / list_orders / cancel_order", "Status from PLACED to DELIVERED; cancel while PLACED or ACCEPTED."),
    ("get_my_profile / update_profile", "Your profile. Chat can only make it safer."),
    ("get_my_preferences", "Your usual order and preference memory."),
]


@router.get("/")
def home(request: Request):
    return render(request, "home.html", user=web_user(request))


@router.get("/connect")
def connect_page(request: Request):
    return render(request, "connect.html", user=web_user(request), mcp_url=f"{PUBLIC_URL}/mcp", tools=MCP_TOOLS)


@router.get("/signup")
def signup_page(request: Request, next: str = ""):
    return render(request, "signup.html", next=safe_next(next))


@router.post("/signup")
def signup(request: Request, email: str = Form(), display_name: str = Form(""), password: str = Form(),
           confirm: str = Form(), next: str = Form(""), csrf: str = Form()):
    check_csrf(request, csrf)
    try:
        email = clean_email(email)
        check_new_password(password, confirm)
        accounts.signup(email, password, display_name)
    except AccountError as exc:
        return render(request, "signup.html", 400, error=str(exc), email=email, display_name=display_name,
                      next=safe_next(next))
    return go(f"/verify?email={quote(email)}&next={quote(safe_next(next))}")


@router.get("/verify")
def verify_page(request: Request, email: str = "", next: str = ""):
    return render(request, "verify.html", email=email, next=safe_next(next))


@router.post("/verify")
def verify(request: Request, email: str = Form(), code: str = Form(), next: str = Form(""), csrf: str = Form()):
    check_csrf(request, csrf)
    try:
        user_id = accounts.verify_email(email, code)
    except AccountError as exc:
        return render(request, "verify.html", 400, error=str(exc), email=email, next=safe_next(next))
    return start_session(user_id, safe_next(next))


@router.post("/verify/resend")
def resend(request: Request, email: str = Form(), next: str = Form(""), csrf: str = Form()):
    check_csrf(request, csrf)
    user = accounts.find_user(email)
    info = "If that account is waiting for verification, a new code was sent."
    try:
        if user and not user["email_verified_at"]:
            accounts.send_code(user["id"], user["email"], "verify_email")
    except AccountError as exc:
        info = str(exc)
    return render(request, "verify.html", email=email, next=safe_next(next), info=info)


@router.get("/login")
def login_page(request: Request, next: str = ""):
    return render(request, "login.html", next=safe_next(next))


@router.post("/login")
def login(request: Request, email: str = Form(), password: str = Form(), next: str = Form(""), csrf: str = Form()):
    check_csrf(request, csrf)
    target = safe_next(next)
    try:
        user = accounts.login(email, password, request.client.host if request.client else "?")
    except AccountError as exc:
        if str(exc) == "verify":
            return go(f"/verify?email={quote(email.strip().lower())}&next={quote(target)}")
        return render(request, "login.html", 400, error=str(exc), email=email, next=target)
    return start_session(user["id"], target)


@router.post("/logout")
def logout(request: Request, next: str = Form(""), csrf: str = Form()):
    check_csrf(request, csrf)
    if token := request.cookies.get(SESSION_COOKIE):
        accounts.end_session(token)
    target = safe_next(next) if next else "/login?msg=logged_out"
    response = go(f"/login?next={quote(target)}" if next else target)
    response.delete_cookie(SESSION_COOKIE)
    return response


# ---------- forgot / reset password ----------

@router.get("/forgot")
def forgot_page(request: Request):
    return render(request, "forgot.html")


@router.post("/forgot")
def forgot(request: Request, email: str = Form(), csrf: str = Form()):
    check_csrf(request, csrf)
    accounts.start_password_reset(email)
    return go(f"/reset?email={quote(email.strip().lower())}&msg=reset_sent")


@router.get("/reset")
def reset_page(request: Request, email: str = ""):
    return render(request, "reset.html", email=email)


@router.post("/reset")
def reset(request: Request, email: str = Form(), code: str = Form(), password: str = Form(),
          confirm: str = Form(), csrf: str = Form()):
    check_csrf(request, csrf)
    try:
        check_new_password(password, confirm)
        accounts.reset_password(email, code, password)
    except AccountError as exc:
        return render(request, "reset.html", 400, error=str(exc), email=email)
    response = go("/login?msg=reset")
    response.delete_cookie(SESSION_COOKIE)
    return response


# ---------- profile setup and account ----------

@router.get("/profile/setup")
def setup_page(request: Request, next: str = ""):
    user = web_user(request)
    if not user:
        return go(f"/login?next={quote(request.url.path + '?' + request.url.query)}")
    return render(request, "setup.html", user=user, next=safe_next(next), **profile_ctx(get_profile(user["id"])))


@router.post("/profile/setup")
async def setup(request: Request):
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    user = web_user(request)
    if not user:
        return go("/login")
    try:
        save_profile(user["id"], profile_from_form(form))
    except (ValidationError, ValueError) as exc:
        error = (profile_errors(exc) if isinstance(exc, ValidationError) else
                 str(exc) if isinstance(exc, ProfileError) else "Check the numbers you entered.")
        return render(request, "setup.html", 400, user=user, error=error, next=safe_next(form.get("next")),
                      **profile_ctx({**dict(form), "allergens": form.getlist("allergens")}))
    return go(safe_next(form.get("next")))


@router.get("/account")
def account_page(request: Request):
    user = web_user(request)
    if not user:
        return go("/login?next=/account")
    profile = get_profile(user["id"])
    if not profile:
        return go("/profile/setup?next=/account")
    from app.commerce.me import memory_text  # late import: me.py pulls in the commerce layer
    return render(request, "account.html", user=user, apps=accounts.connected_apps(user["id"]),
                  memory=memory_text(user["id"]), **profile_ctx(profile))


def _account_error(request: Request, user: dict, error: str, tab: str = "profile"):
    from app.commerce.me import memory_text  # late import: me.py pulls in the commerce layer
    return render(request, "account.html", 400, user=user, error=error, tab=tab, memory=memory_text(user["id"]),
                  apps=accounts.connected_apps(user["id"]), **profile_ctx(get_profile(user["id"])))


@router.post("/account/profile")
async def account_profile(request: Request):
    form = await request.form()
    check_csrf(request, form.get("csrf", ""))
    user = web_user(request)
    if not user:
        return go("/login?next=/account")
    try:
        accounts.set_display_name(user["id"], form.get("display_name", ""))
        save_profile(user["id"], profile_from_form(form))
    except ValidationError as exc:
        return _account_error(request, user, profile_errors(exc))
    except ProfileError as exc:
        return _account_error(request, user, str(exc))
    except ValueError:
        return _account_error(request, user, "Check the numbers you entered.")
    return go("/account?msg=saved")


@router.post("/account/password")
def account_password(request: Request, current: str = Form(), password: str = Form(), confirm: str = Form(),
                     csrf: str = Form()):
    check_csrf(request, csrf)
    user = web_user(request)
    if not user:
        return go("/login?next=/account")
    try:
        check_new_password(password, confirm)
        accounts.change_password(user["id"], current, password, keep_session=request.cookies[SESSION_COOKIE])
    except AccountError as exc:
        return _account_error(request, user, str(exc), "security")
    return go("/account?msg=password#security")


@router.post("/account/email")
def account_email_start(request: Request, current: str = Form(), new_email: str = Form(), csrf: str = Form()):
    check_csrf(request, csrf)
    user = web_user(request)
    if not user:
        return go("/login?next=/account")
    try:
        new_email = clean_email(new_email)
        accounts.start_email_change(user["id"], current, new_email)
    except AccountError as exc:
        return _account_error(request, user, str(exc), "security")
    return render(request, "email_confirm.html", user=user, new_email=new_email)


@router.post("/account/email/confirm")
def account_email_confirm(request: Request, new_email: str = Form(), old_code: str = Form(), new_code: str = Form(),
                          csrf: str = Form()):
    check_csrf(request, csrf)
    user = web_user(request)
    if not user:
        return go("/login?next=/account")
    try:
        accounts.confirm_email_change(user["id"], new_email, old_code, new_code,
                                      keep_session=request.cookies[SESSION_COOKIE])
    except AccountError as exc:
        return render(request, "email_confirm.html", 400, user=user, new_email=new_email, error=str(exc))
    return go("/account?msg=email#security")


@router.post("/account/apps/disconnect")
def account_disconnect(request: Request, client_id: str = Form(), csrf: str = Form()):
    check_csrf(request, csrf)
    user = web_user(request)
    if not user:
        return go("/login?next=/account")
    accounts.disconnect_app(user["id"], client_id)
    return go("/account?msg=disconnected#apps")


@router.get("/email/revert")
def revert_page(request: Request, token: str = ""):
    return render(request, "revert.html", token=token)


@router.post("/email/revert")
def revert(request: Request, token: str = Form(), csrf: str = Form()):
    check_csrf(request, csrf)
    try:
        accounts.revert_email_change(token)
    except AccountError as exc:
        return render(request, "revert.html", 400, token=token, error=str(exc))
    response = go("/login?msg=reverted")
    response.delete_cookie(SESSION_COOKIE)
    return response


# ---------- OAuth consent (Claude, Cursor, MCP Inspector) ----------

@router.get("/oauth/consent")
def consent_page(request: Request, request_id: str = ""):
    request_id = request_id or request.query_params.get("request", "")
    here = f"/oauth/consent?request={quote(request_id)}"
    found = oauth.load_request(request_id)
    if not found:
        return render(request, "message.html", 400, title="Sign-in finished or expired", text=EXPIRED_TEXT)
    row, client = found
    user = web_user(request)
    if not user:
        return go(f"/login?next={quote(here)}")
    profile = get_profile(user["id"])
    if not profile:
        return go(f"/profile/setup?next={quote(here)}")
    return render(request, "consent.html", user=user, profile=profile, request_id=request_id, here=here,
                  client_name=client.client_name or "An app",
                  redirect_host=urlparse(row["params"]["redirect_uri"]).hostname)


@router.post("/oauth/consent")
def consent(request: Request, request_id: str = Form(), action: str = Form(), csrf: str = Form()):
    check_csrf(request, csrf)
    user = web_user(request)
    if not user:
        return go(f"/login?next={quote('/oauth/consent?request=' + request_id)}")
    try:
        url = oauth.approve(request_id, user["id"]) if action == "allow" else oauth.deny(request_id)
    except AccountError:
        return render(request, "message.html", 400, title="Sign-in finished or expired", text=EXPIRED_TEXT)
    return go(url)


EXPIRED_TEXT = ("This sign-in link was already used or has expired. If you clicked Allow in another tab, the app is "
                "already connected: close this tab and go back to it. Otherwise start the connection again from the app.")
