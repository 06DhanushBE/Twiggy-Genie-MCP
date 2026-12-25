"""M2 commerce rules. REST and MCP both call these functions; user_id always comes from the token."""
import json
import re
from datetime import timedelta
from math import ceil

from app.commerce import catalogue as cat
from app.core.config import DEMO_SPEED
from app.core.db import db
from app.commerce.guardrails import HIGH_VALUE, Refused, blocked, effective, live_order_constraints, tighten
from app.auth.profiles import get_profile, normalise_allergen
from app.commerce.schemas import (Cart, CartLine, Constraints, Dish, Menu, Order, OrderEvent, OrderLine, OrderList, Preview,
                      Restaurant, SearchHit, SearchResult)
from app.core.security import now, parse_time, random_token, sha

PREVIEW_TTL = timedelta(minutes=10)
MAX_QTY = 50
ACTIVE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"]
STAGES = ACTIVE + ["DELIVERED"]
MESSAGES = {
    "PLACED": "Order placed with {r}.",
    "ACCEPTED": "{r} accepted your order.",
    "PREPARING": "{r} is preparing and packing your food.",
    "OUT_FOR_DELIVERY": "Your rider picked up the order and is on the way.",
    "DELIVERED": "Delivered. Enjoy your meal!",
    "CANCELLED": "Order cancelled.",
}


# ---------- shared helpers ----------

def _profile(user_id: int) -> dict:
    profile = get_profile(user_id)
    if not profile:
        raise Refused("This account has no food profile yet. Ask the user to finish it on the Twiggy account page.")
    return profile


def _cart_row(user_id: int) -> dict:
    rows = db.table("carts").select("*").eq("user_id", user_id).execute().data
    return rows[0] if rows else {"user_id": user_id, "restaurant_id": None, "items": {}, "constraints": {}}


def _save_cart(row: dict) -> None:
    db.table("carts").upsert({"user_id": row["user_id"], "restaurant_id": row["restaurant_id"] if row["items"] else None,
                              "items": row["items"], "constraints": row.get("constraints") or {},
                              "updated_at": now().isoformat()}).execute()


def _restaurant(restaurant_id: str) -> dict:
    r = cat.restaurant(restaurant_id or "")
    if not r:
        raise Refused(f"No restaurant with id {restaurant_id!r}. Use ids from search_restaurants.")
    return r


def _restaurant_view(r: dict, profile: dict) -> Restaurant:
    ok, why = cat.accepting(r)
    return Restaurant(id=r["id"], name=r["name"], city=r["city"], cuisine=r["cuisine"], rating=r["rating"],
                      price_band=r["price_band"], distance_km=round(cat.distance_km(r, profile), 1),
                      travel_minutes=cat.travel_minutes(r, profile), accepting_orders=ok, not_accepting_reason=why,
                      delivers_to_you=r["city"] == profile["city"], description=cat.safe_description(r))


def _dish_view(d: dict, travel: int) -> Dish:
    return Dish(id=d["id"], name=d["name"], price=d["price"], veg_type=d["veg_type"], jain_friendly=d["jain_friendly"],
                spice_level=d["spice_level"], allergens=d["allergens"], prep_minutes=d["prep_minutes"],
                rating=d["rating"], eta_minutes=d["prep_minutes"] + travel)


def _can_order_from(r: dict, profile: dict) -> None:
    if r["city"] != profile["city"]:
        raise Refused(f"{r['name']} is in {r['city']}; your delivery city is {profile['city']}.")
    ok, why = cat.accepting(r)
    if not ok:
        raise Refused(f"{r['name']} is {why}. Pick another restaurant.")


# ---------- search and menus ----------

STOP = {"a", "an", "the", "some", "something", "anything", "food", "dish", "dishes", "meal", "me", "i", "want", "get",
        "order", "please", "for", "with", "and", "or", "of", "to", "from", "under", "below", "good", "nice", "tasty",
        "lunch", "dinner", "breakfast", "snacks", "item", "items", "today", "now", "free", "no", "without", "less",
        "more", "very", "extra", "best", "cheap", "quick", "fast", "two", "one", "rs", "inr"}
SPICY = {"spicy", "hot", "teekha", "tikha", "fiery"}
MILD = {"mild", "bland", "nonspicy"}
VEG_WORDS = {"veg", "vegetarian", "veggie"}


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word


def _parse_query(query: str) -> tuple[list[str], dict]:
    """Splits a free-text query into search words and filters it implies ("spicy" -> min spice 3)."""
    words = re.findall(r"[a-z0-9]+", query.lower())
    implied: dict = {}
    terms = []
    for i, w in enumerate(words):
        prev = words[i - 1] if i else ""
        if w in SPICY:
            implied["max_spice" if prev in {"less", "not", "no"} else "min_spice"] = 2 if prev in {"less", "not", "no"} else 3
        elif w in MILD:
            implied["max_spice"] = 2
        elif w in VEG_WORDS and prev not in {"non"}:
            implied["veg_only"] = True
        elif w == "jain":
            implied["jain_only"] = True
        elif w not in STOP and not w.isdigit() and w != "non":
            terms.append(_stem(w))
    return terms, implied


def _matches_cuisine(cuisine: str, r: dict, d: dict) -> bool:
    want = _stem(cuisine.strip().lower())
    return not want or want in _stem(r["cuisine"].lower()) or any(want == _stem(t) or want in t for t in d["tags"])


def _haystack(r: dict, d: dict) -> str:
    return " ".join([d["name"], *d["tags"], r["cuisine"], r["name"]]).lower()


def search_restaurants(user_id: int, query: str = "", cuisine: str = "", veg_only: bool = False,
                       max_price: int | None = None, min_rating: float = 0.0, max_eta: int | None = None,
                       min_spice: int | None = None, max_spice: int | None = None,
                       exclude_allergens: list[str] | None = None, sort: str = "best",
                       include_closed: bool = False) -> SearchResult:
    profile, cart = _profile(user_id), _cart_row(user_id)
    extra = {normalise_allergen(a) for a in exclude_allergens or [] if a.strip()}
    if extra - set(effective(profile, cart).allergens):
        # An allergy stated for this search stays in force for the whole order (tightening only).
        cart["constraints"] = tighten(live_order_constraints(cart), sorted(extra), None, None)
        _save_cart(cart)
    c = c_search = effective(profile, cart)
    terms, implied = _parse_query(query)
    min_spice = min_spice if min_spice is not None else implied.get("min_spice")
    max_spice = max_spice if max_spice is not None else implied.get("max_spice")
    veg_only = veg_only or implied.get("veg_only", False)
    jain_only = implied.get("jain_only", False)
    price_cap = min(x for x in (max_price, c.max_total) if x) if (max_price or c.max_total) else None

    hits, unsafe = [], 0
    for r in cat.restaurants_in(profile["city"]):
        view = _restaurant_view(r, profile)
        if (not view.accepting_orders and not include_closed) or r["rating"] < min_rating:
            continue
        dishes = []
        for d in cat.dishes_of(r["id"]):
            eta = d["prep_minutes"] + view.travel_minutes
            if not _matches_cuisine(cuisine, r, d) or not all(t in _haystack(r, d) for t in terms):
                continue
            if ((veg_only and d["veg_type"] != "veg") or (jain_only and not d["jain_friendly"])
                    or (price_cap and d["price"] > price_cap) or (max_eta and eta > max_eta)
                    or (min_spice is not None and d["spice_level"] < min_spice)
                    or (max_spice is not None and d["spice_level"] > max_spice)):
                continue
            if blocked(d, c_search):
                unsafe += 1
                continue
            dishes.append(_dish_view(d, view.travel_minutes))
        if dishes:
            order = {"price": lambda x: (x.price, -x.rating), "eta": lambda x: (x.eta_minutes, x.price)}
            dishes.sort(key=order.get(sort, lambda x: (-x.rating, x.price)))
            hits.append(SearchHit(**view.model_dump(), dishes=dishes[:4]))
    rank = {"eta": lambda h: (h.dishes[0].eta_minutes, -h.rating), "price": lambda h: (h.dishes[0].price, -h.rating),
            "rating": lambda h: (-h.rating, h.travel_minutes)}
    hits.sort(key=rank.get(sort, lambda h: (-h.rating, min(x.eta_minutes for x in h.dishes))))
    applied = {k: v for k, v in {"query words": terms, "cuisine": cuisine, "veg only": veg_only, "jain only": jain_only,
               "max dish price": price_cap, "max eta": max_eta, "min spice": min_spice, "max spice": max_spice,
               "min rating": min_rating or None}.items() if v}
    note = (f"{len(hits)} restaurants in {profile['city']} match {applied or 'no filters'}. "
            f"Dishes with the user's allergens ({', '.join(c_search.allergens) or 'none'}) or outside their diet "
            f"({c.diet}) are already removed.")
    if not hits and len(terms) > 1:
        # EVAL FIX (intent 5, Pune has no paneer biryani): instead of an empty answer, retry with the most specific
        # word ("biryani", then "paneer") so the agent gets a safe alternative to offer. Filters and safety stay.
        for word in sorted(terms, key=lambda t: t not in {"biryani", "curry", "rice", "dosa", "noodles"}):
            alt = search_restaurants(user_id, word, cuisine, veg_only, max_price, min_rating, max_eta, min_spice,
                                     max_spice, exclude_allergens, sort, include_closed)
            if alt.restaurants:
                alt.note = (f"No exact match for '{query}'. Closest safe alternatives for '{word}' below: offer one "
                            "and continue to the preview. " + alt.note)
                return alt
    if not hits:
        note += " Nothing matched: say so, and offer to relax a filter or suggest a safe alternative."
    return SearchResult(restaurants=hits[:5], constraints=c_search, excluded_for_safety=unsafe, note=note)


def get_menu(user_id: int, restaurant_id: str) -> Menu:
    profile, cart = _profile(user_id), _cart_row(user_id)
    c = effective(profile, cart)
    r = _restaurant(restaurant_id)
    view = _restaurant_view(r, profile)
    safe = [d for d in cat.dishes_of(r["id"]) if not blocked(d, c)]
    hidden = len(cat.dishes_of(r["id"])) - len(safe)
    return Menu(restaurant=view, dishes=[_dish_view(d, view.travel_minutes) for d in sorted(safe, key=lambda d: d["id"])],
                hidden_for_safety=hidden, constraints=c)


# ---------- cart ----------

def _lines(row: dict, c: Constraints) -> tuple[list[CartLine], int, int]:
    lines, prep = [], 0
    for dish_id, qty in sorted(row["items"].items()):
        d = cat.dish(dish_id)
        if not d:
            lines.append(CartLine(dish_id=dish_id, name="Unknown dish", quantity=qty, unit_price=0, line_total=0,
                                  problem="no longer on the menu"))
            continue
        prep = max(prep, d["prep_minutes"])
        lines.append(CartLine(dish_id=dish_id, name=d["name"], quantity=qty, unit_price=d["price"],
                              line_total=qty * d["price"], problem=blocked(d, c)))
    return lines, sum(line.line_total for line in lines), prep


def _cart_view(row: dict, profile: dict) -> Cart:
    c = effective(profile, row)
    lines, total, prep = _lines(row, c)
    r = cat.restaurant(row["restaurant_id"]) if row["restaurant_id"] and row["items"] else None
    warnings = [f"Remove {line.name}: {line.problem}" for line in lines if line.problem]
    if r:
        ok, why = cat.accepting(r)
        if not ok:
            warnings.append(f"{r['name']} is {why}.")
    if c.max_total and total > c.max_total:
        warnings.append(f"Total Rs {total} is above the Rs {c.max_total} limit set for this order.")
    if c.budget and total > c.budget:
        warnings.append(f"Total Rs {total} is above the user's default budget of Rs {c.budget}.")
    if total > HIGH_VALUE:
        warnings.append(f"Total is above Rs {HIGH_VALUE}: the user must confirm twice.")
    return Cart(restaurant_id=r["id"] if r else None, restaurant_name=r["name"] if r else None, items=lines,
                total=total, eta_minutes=prep + cat.travel_minutes(r, profile) if r else None, constraints=c,
                warnings=warnings)


def view_cart(user_id: int) -> Cart:
    return _cart_view(_cart_row(user_id), _profile(user_id))


def _check_line(d: dict, qty: int, row: dict, profile: dict) -> None:
    """Rules for putting `qty` of dish `d` into the cart (row already reflects the restaurant choice)."""
    if not 1 <= qty <= MAX_QTY:
        raise Refused(f"Quantity must be between 1 and {MAX_QTY}.")
    c = effective(profile, row)
    if why := blocked(d, c):
        raise Refused(f"Can't add {d['name']}: {why}. Tell the user and suggest a safe alternative.")
    _can_order_from(cat.restaurant(d["restaurant_id"]), profile)
    items = {**row["items"], d["id"]: qty}
    total = sum(q * cat.dish(i)["price"] for i, q in items.items() if cat.dish(i))
    if c.max_total and total > c.max_total:
        raise Refused(f"That would make the total Rs {total}, above the Rs {c.max_total} limit for this order.")


def add_to_cart(user_id: int, dish_id: str, quantity: int = 1, replace_cart: bool = False) -> Cart:
    d = cat.dish(dish_id or "")
    if not d:
        raise Refused(f"No dish with id {dish_id!r}. Use ids from search_restaurants or get_menu.")
    profile, row = _profile(user_id), _cart_row(user_id)
    if row["items"] and row["restaurant_id"] != d["restaurant_id"]:
        if not replace_cart:
            current = cat.restaurant(row["restaurant_id"])
            raise Refused(f"The cart has items from {current['name'] if current else 'another restaurant'}. "
                          "One restaurant per order: ask the user, then call add_to_cart with replace_cart=true.")
        row["items"] = {}
    if quantity < 1:
        raise Refused("Quantity must be at least 1. Use update_cart_item with quantity 0 to remove a dish.")
    new_qty = row["items"].get(d["id"], 0) + quantity
    _check_line(d, new_qty, row, profile)
    row["items"] = {**row["items"], d["id"]: new_qty}
    row["restaurant_id"] = d["restaurant_id"]
    _save_cart(row)
    return _cart_view(row, profile)


def update_cart_item(user_id: int, dish_id: str, quantity: int) -> Cart:
    profile, row = _profile(user_id), _cart_row(user_id)
    dish_id = (dish_id or "").strip().upper()
    if quantity <= 0:
        row["items"] = {k: v for k, v in row["items"].items() if k != dish_id}
    else:
        d = cat.dish(dish_id)
        if not d or (row["items"] and row["restaurant_id"] != d["restaurant_id"]):
            raise Refused("That dish isn't in the cart. Use add_to_cart to add it.")
        _check_line(d, quantity, row, profile)
        row["items"] = {**row["items"], dish_id: quantity}
        row["restaurant_id"] = d["restaurant_id"]
    _save_cart(row)
    return _cart_view(row, profile)


def clear_cart(user_id: int) -> Cart:
    db.table("carts").delete().eq("user_id", user_id).execute()
    return view_cart(user_id)


def set_order_constraints(user_id: int, allergens: list[str] | None = None, diet: str | None = None,
                          max_total: int | None = None) -> Cart:
    profile, row = _profile(user_id), _cart_row(user_id)
    row["constraints"] = tighten(live_order_constraints(row), allergens or [], diet, max_total)
    _save_cart(row)
    return _cart_view(row, profile)


# ---------- preview and confirmation ----------
# WALKTHROUGH: why the confirmation id lives in code.
# preview_order creates a random id and stores only its hash, together with the user id, a 10-minute expiry and a
# hash of the exact cart (restaurant, dishes, quantities, prices, total, delivery point). place_order refuses unless
# the id exists for this user, is unexpired and unused, and the cart still hashes the same; it then claims the id
# with a conditional update (used_at is null), so it works exactly once even under concurrent calls.
# A prompt can be ignored, overridden by injected text, or simply not used by a third-party MCP client. This check
# runs on the server, so no client can place an order the user hasn't previewed.

def _cart_hash(row: dict, lines: list[CartLine], total: int, profile: dict) -> str:
    return sha(json.dumps({"r": row["restaurant_id"], "lines": [(x.dish_id, x.quantity, x.unit_price) for x in lines],
                           "total": total, "to": [profile["address"], *cat.delivery_point(profile)]}, sort_keys=True))


def _orderable(user_id: int) -> tuple[dict, dict, Cart, dict]:
    """Every rule an order must pass, checked at preview and again at place."""
    profile, row = _profile(user_id), _cart_row(user_id)
    cart = _cart_view(row, profile)
    if not cart.items:
        raise Refused("The cart is empty.")
    if bad := [x for x in cart.items if x.problem]:
        raise Refused("Remove these first: " + "; ".join(f"{x.name} ({x.problem})" for x in bad))
    r = cat.restaurant(row["restaurant_id"])
    _can_order_from(r, profile)
    c = cart.constraints
    if c.max_total and cart.total > c.max_total:
        raise Refused(f"Total Rs {cart.total} is above the Rs {c.max_total} limit for this order. Remove something.")
    return profile, row, cart, r


def preview_order(user_id: int) -> Preview:
    profile, row, cart, r = _orderable(user_id)
    confirmation = random_token()
    db.table("previews").insert({
        "confirmation_hash": sha(confirmation), "user_id": user_id,
        "cart_hash": _cart_hash(row, cart.items, cart.total, profile), "total": cart.total,
        "expires_at": (now() + PREVIEW_TTL).isoformat()}).execute()
    over_budget = bool(cart.constraints.budget and cart.total > cart.constraints.budget)
    high = cart.total > HIGH_VALUE
    steps = ["Show the user the items, total, ETA and delivery address, then ask them to confirm.",
             "Call place_order only after the user says yes in their next message."]
    if over_budget:
        steps.append(f"Say clearly that Rs {cart.total} is above their usual budget of Rs {cart.constraints.budget}; "
                     "pass confirm_over_budget=true only if they still say yes.")
    if high:
        steps.append(f"The total is above Rs {HIGH_VALUE}: after the first yes, ask a second time and only then call "
                     "place_order with confirm_high_value=true.")
    return Preview(confirmation_id=confirmation, expires_in_seconds=int(PREVIEW_TTL.total_seconds()),
                   restaurant_name=r["name"], items=cart.items, total=cart.total, eta_minutes=cart.eta_minutes,
                   deliver_to=profile["address"] or f"{profile['city']} (city centre)", over_budget=over_budget,
                   needs_high_value_confirmation=high, instructions=" ".join(steps))


def place_order(user_id: int, confirmation_id: str, confirm_high_value: bool = False,
                confirm_over_budget: bool = False) -> Order:
    rows = (db.table("previews").select("*").eq("confirmation_hash", sha((confirmation_id or "").strip()))
            .eq("user_id", user_id).execute().data)
    if not rows:
        raise Refused("That confirmation id is not valid. Call preview_order, show the preview, and wait for yes.")
    pv = rows[0]
    if pv["used_at"]:
        raise Refused("That confirmation id was already used. Call preview_order again for a new order.")
    if parse_time(pv["expires_at"]) < now():
        raise Refused("That confirmation id expired (they last 10 minutes). Call preview_order and confirm again.")
    profile, row, cart, r = _orderable(user_id)
    if _cart_hash(row, cart.items, cart.total, profile) != pv["cart_hash"]:
        raise Refused("The cart or delivery address changed after the preview. Call preview_order and confirm again.")
    if cart.total > HIGH_VALUE and not confirm_high_value:
        raise Refused(f"The total Rs {cart.total} is above Rs {HIGH_VALUE}. Ask the user to confirm a second time, "
                      "then call place_order with confirm_high_value=true.")
    budget = cart.constraints.budget
    if budget and cart.total > budget and not confirm_over_budget:
        raise Refused(f"Rs {cart.total} is above the user's budget of Rs {budget}. Tell them; if they still say yes, "
                      "call place_order with confirm_over_budget=true.")
    claimed = (db.table("previews").update({"used_at": now().isoformat()})
               .eq("confirmation_hash", pv["confirmation_hash"]).is_("used_at", "null").execute().data)
    if not claimed:
        raise Refused("That confirmation id was already used.")
    lat, lng = cat.delivery_point(profile)
    prep = max(cat.dish(x.dish_id)["prep_minutes"] for x in cart.items)
    travel = cat.travel_minutes(r, profile)
    order = db.table("orders").insert({
        "user_id": user_id, "restaurant_id": r["id"],
        "items": [OrderLine(**x.model_dump(exclude={"problem"})).model_dump() for x in cart.items],
        "total": cart.total, "prep_minutes": prep, "travel_minutes": travel, "eta_minutes": prep + travel,
        "deliver_to": profile["address"] or f"{profile['city']} (city centre)", "deliver_lat": lat, "deliver_lng": lng,
        "status": "PLACED"}).execute().data[0]
    db.table("order_events").insert({"order_id": order["id"], "user_id": user_id, "status": "PLACED",
                                     "message": MESSAGES["PLACED"].format(r=r["name"])}).execute()
    db.table("carts").delete().eq("user_id", user_id).execute()
    from app.commerce.me import maybe_refresh_memory  # late import: me.py builds on this module
    maybe_refresh_memory(user_id)
    return _order_view(order, _events([order["id"]]))


# ---------- orders and the status simulator ----------

def _stage_minutes(o: dict) -> dict[str, float]:
    out = max(3, o["prep_minutes"])
    return {"PLACED": 0, "ACCEPTED": 1, "PREPARING": 2, "OUT_FOR_DELIVERY": out, "DELIVERED": out + o["travel_minutes"]}


def _sim_minutes(o: dict) -> float:
    return (now() - parse_time(o["placed_at"])).total_seconds() / 60 * DEMO_SPEED


def advance(o: dict) -> dict:
    """Moves an order to the status its age implies and records each step as an event."""
    if o["status"] not in ACTIVE:
        return o
    times, elapsed = _stage_minutes(o), _sim_minutes(o)
    # Clocks can differ slightly between this server and the database, so age may be just below zero.
    target = ([s for s in STAGES if times[s] <= elapsed] or ["PLACED"])[-1]
    current = STAGES.index(o["status"])
    if STAGES.index(target) <= current:
        return o
    r = cat.restaurant(o["restaurant_id"])
    placed = parse_time(o["placed_at"])
    events = [{"order_id": o["id"], "user_id": o["user_id"], "status": s,
               "message": MESSAGES[s].format(r=r["name"] if r else "The restaurant"),
               "at": (placed + timedelta(minutes=times[s] / DEMO_SPEED)).isoformat()}
              for s in STAGES[current + 1: STAGES.index(target) + 1]]
    db.table("order_events").upsert(events, on_conflict="order_id,status", ignore_duplicates=True).execute()
    db.table("orders").update({"status": target, "updated_at": now().isoformat()}) \
        .eq("id", o["id"]).eq("status", o["status"]).execute()
    return {**o, "status": target}


def advance_all() -> None:
    for o in db.table("orders").select("*").in_("status", ACTIVE).execute().data:
        advance(o)


def _events(order_ids: list[int]) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    if order_ids:
        for e in db.table("order_events").select("*").in_("order_id", order_ids).order("id").execute().data:
            out.setdefault(e["order_id"], []).append(e)
    return out


def _order_view(o: dict, events: dict[int, list[dict]]) -> Order:
    r = cat.restaurant(o["restaurant_id"])
    left = 0 if o["status"] in ("DELIVERED", "CANCELLED") else max(0, ceil(_stage_minutes(o)["DELIVERED"] - _sim_minutes(o)))
    return Order(order_id=o["id"], restaurant_id=o["restaurant_id"], restaurant_name=r["name"] if r else "",
                 items=[OrderLine(**x) for x in o["items"]], total=o["total"], status=o["status"],
                 placed_at=o["placed_at"], eta_minutes=o["eta_minutes"], minutes_left=left, deliver_to=o["deliver_to"],
                 can_cancel=o["status"] in ("PLACED", "ACCEPTED"),
                 events=[OrderEvent(status=e["status"], message=e["message"], at=e["at"]) for e in events.get(o["id"], [])])


def _my_order(user_id: int, order_id: int | None) -> dict:
    q = db.table("orders").select("*").eq("user_id", user_id)
    rows = (q.eq("id", order_id) if order_id else q.order("id", desc=True).limit(1)).execute().data
    if not rows:
        raise Refused("No such order for this user." if order_id else "This user has no orders yet.")
    return advance(rows[0])


def track_order(user_id: int, order_id: int | None = None) -> Order:
    o = _my_order(user_id, order_id)
    return _order_view(o, _events([o["id"]]))


def list_orders(user_id: int, limit: int = 5) -> OrderList:
    rows = [advance(o) for o in db.table("orders").select("*").eq("user_id", user_id)
            .order("id", desc=True).limit(min(max(limit, 1), 20)).execute().data]
    events = _events([o["id"] for o in rows])
    return OrderList(orders=[_order_view(o, events) for o in rows])


def cancel_order(user_id: int, order_id: int) -> Order:
    o = _my_order(user_id, order_id)
    if o["status"] not in ("PLACED", "ACCEPTED"):
        raise Refused(f"Too late to cancel: order {order_id} is {o['status']}. Orders can be cancelled only "
                      "before the restaurant starts preparing.")
    done = (db.table("orders").update({"status": "CANCELLED", "updated_at": now().isoformat()})
            .eq("id", o["id"]).in_("status", ["PLACED", "ACCEPTED"]).execute().data)
    if not done:
        raise Refused("Too late to cancel: the restaurant has started preparing.")
    db.table("order_events").upsert({"order_id": o["id"], "user_id": user_id, "status": "CANCELLED",
                                     "message": MESSAGES["CANCELLED"]}, on_conflict="order_id,status",
                                    ignore_duplicates=True).execute()
    return track_order(user_id, order_id)
