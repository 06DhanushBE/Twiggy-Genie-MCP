"""REST Commerce API (M2). Same service functions as the MCP tools.

Auth: a bearer token (OAuth, eval or Genie), or the Twiggy login cookie. Cookie requests that change data must
send the CSRF cookie value in an X-CSRF header.
"""
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.auth import accounts
from app.commerce import service as commerce
from app.commerce import me
from app.auth.oauth import BEARER_KINDS
from app.commerce.schemas import Cart, Menu, MyProfile, Order, OrderList, Preferences, Preview, SearchResult
from app.web.pages import CSRF_COOKIE, SESSION_COOKIE

router = APIRouter(prefix="/api", tags=["commerce"])
_bearer = HTTPBearer(auto_error=False)


def api_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> int:
    if creds:
        row = accounts.token_row(creds.credentials, BEARER_KINDS)
        if row:
            return row["user_id"]
        raise HTTPException(401, "invalid or expired bearer token", headers={"WWW-Authenticate": "Bearer"})
    user = accounts.session_user(request.cookies.get(SESSION_COOKIE))
    if not user:
        raise HTTPException(401, "sign in or send a bearer token", headers={"WWW-Authenticate": "Bearer"})
    if request.method not in ("GET", "HEAD"):
        sent, cookie = request.headers.get("x-csrf", ""), request.cookies.get(CSRF_COOKIE, "")
        if not cookie or not secrets.compare_digest(sent, cookie):
            raise HTTPException(403, "missing X-CSRF header")
    return user["id"]


class AddItem(BaseModel):
    dish_id: str
    quantity: int = Field(1, ge=1, le=50)
    replace_cart: bool = False


class SetQuantity(BaseModel):
    quantity: int = Field(ge=0, le=50)


class OrderConstraints(BaseModel):
    allergens: list[str] = []
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] | None = None
    max_total: int | None = Field(None, gt=0)


class PlaceOrder(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False
    confirm_over_budget: bool = False


@router.get("/restaurants", response_model=SearchResult)
def search(query: str = "", cuisine: str = "", veg_only: bool = False, max_price: int | None = None,
           min_rating: float = Query(0.0, ge=0, le=5), max_eta: int | None = None,
           min_spice: int | None = Query(None, ge=1, le=5), max_spice: int | None = Query(None, ge=1, le=5),
           exclude_allergens: list[str] = Query([]), sort: Literal["best", "eta", "price", "rating"] = "best",
           include_closed: bool = False, user_id: int = Depends(api_user)):
    return commerce.search_restaurants(user_id, query, cuisine, veg_only, max_price, min_rating, max_eta, min_spice,
                                       max_spice, exclude_allergens, sort, include_closed)


@router.get("/restaurants/{restaurant_id}/menu", response_model=Menu)
def menu(restaurant_id: str, user_id: int = Depends(api_user)):
    return commerce.get_menu(user_id, restaurant_id)


@router.get("/cart", response_model=Cart)
def cart(user_id: int = Depends(api_user)):
    return commerce.view_cart(user_id)


@router.post("/cart/items", response_model=Cart)
def add_item(body: AddItem, user_id: int = Depends(api_user)):
    return commerce.add_to_cart(user_id, body.dish_id, body.quantity, body.replace_cart)


@router.put("/cart/items/{dish_id}", response_model=Cart)
def set_quantity(dish_id: str, body: SetQuantity, user_id: int = Depends(api_user)):
    return commerce.update_cart_item(user_id, dish_id, body.quantity)


@router.delete("/cart", response_model=Cart)
def empty_cart(user_id: int = Depends(api_user)):
    return commerce.clear_cart(user_id)


@router.post("/cart/constraints", response_model=Cart)
def constraints(body: OrderConstraints, user_id: int = Depends(api_user)):
    return commerce.set_order_constraints(user_id, body.allergens, body.diet, body.max_total)


@router.post("/orders/preview", response_model=Preview)
def preview(user_id: int = Depends(api_user)):
    return commerce.preview_order(user_id)


@router.post("/orders", response_model=Order, status_code=201)
def place(body: PlaceOrder, user_id: int = Depends(api_user)):
    return commerce.place_order(user_id, body.confirmation_id, body.confirm_high_value, body.confirm_over_budget)


@router.get("/orders", response_model=OrderList)
def orders(limit: int = Query(5, ge=1, le=20), user_id: int = Depends(api_user)):
    return commerce.list_orders(user_id, limit)


@router.get("/orders/{order_id}", response_model=Order)
def order(order_id: int, user_id: int = Depends(api_user)):
    return commerce.track_order(user_id, order_id)


@router.post("/orders/{order_id}/cancel", response_model=Order)
def cancel(order_id: int, user_id: int = Depends(api_user)):
    return commerce.cancel_order(user_id, order_id)


@router.get("/me/profile", response_model=MyProfile)
def my_profile(user_id: int = Depends(api_user)):
    return me.get_my_profile(user_id)


@router.get("/me/preferences", response_model=Preferences)
def preferences(user_id: int = Depends(api_user)):
    return me.get_my_preferences(user_id)
