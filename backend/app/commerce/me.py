"""The signed-in user's own data: profile read/edit from chat, and preference memory (G2)."""
from collections import Counter
from datetime import datetime

from app.commerce import catalogue as cat
from app.auth.accounts import get_user, set_display_name
from app.commerce.service import list_orders
from app.core.config import MEMORY_EVERY
from app.core.db import db
from app.commerce.guardrails import DIET_RANK, Refused
from app.auth.profiles import Profile, get_profile, normalise_allergen, save_profile
from app.commerce.schemas import MyProfile, OrderLine, Preferences, Usual
from app.core.security import now


def get_my_profile(user_id: int) -> MyProfile:
    return MyProfile(display_name=get_user(user_id)["display_name"], profile=Profile(**get_profile(user_id)))


def update_my_profile(user_id: int, display_name: str | None = None, address: str | None = None,
                      city: str | None = None, lat: float | None = None, lng: float | None = None,
                      budget: int | None = None, add_allergens: list[str] | None = None,
                      diet: str | None = None) -> MyProfile:
    """Chat may only make the profile safer or change logistics. Loosening needs the account page."""
    current = get_profile(user_id)
    changes: dict = {}
    if diet:
        if diet not in DIET_RANK:
            raise Refused("diet must be one of veg, jain, eggetarian, nonveg")
        if DIET_RANK[diet] < DIET_RANK[current["diet"]]:
            raise Refused(f"Relaxing the diet from {current['diet']} to {diet} can only be done by the user on the "
                          "Twiggy account page (/account), not from chat.")
        changes["diet"] = diet
    if add_allergens:
        changes["allergens"] = sorted(set(current["allergens"]) | {normalise_allergen(a) for a in add_allergens})
    for key, value in {"address": address, "city": city, "budget": budget}.items():
        if value is not None:
            changes[key] = value
    if lat is not None or lng is not None:
        changes.update(lat=lat, lng=lng)
    elif address is not None or city is not None:
        changes.update(lat=None, lng=None)  # a new address without coordinates -> use the city centre
    profile = Profile(**{**current, **changes})  # validates city, budget, coordinates
    if changes:
        save_profile(user_id, profile)
    if display_name is not None:
        set_display_name(user_id, display_name)
    note = "Saved. To remove an allergy, relax the diet, or change email or password, use the account page." \
        if changes or display_name is not None else "Nothing to change."
    return MyProfile(display_name=get_user(user_id)["display_name"], profile=profile, note=note)


# ---------- G2 preference memory ----------

def _placed(user_id: int) -> list[dict]:
    return (db.table("orders").select("*").eq("user_id", user_id).neq("status", "CANCELLED")
            .order("id", desc=True).limit(50).execute().data)


def _usual(orders: list[dict]) -> Usual | None:
    if not orders:
        return None
    rid, times = Counter(o["restaurant_id"] for o in orders).most_common(1)[0]
    r = cat.restaurant(rid)
    if not r:
        return None
    latest = next(o for o in orders if o["restaurant_id"] == rid)  # most recent order there
    return Usual(restaurant_id=rid, restaurant_name=r["name"], times_ordered=times,
                 items=[OrderLine(**x) for x in latest["items"]], accepting_orders=cat.accepting(r)[0])


def build_memory(user_id: int) -> str:
    """Deterministic markdown summary of past orders. Built from our own data, not from LLM text."""
    user, profile, orders = get_user(user_id), get_profile(user_id), _placed(user_id)
    lines = [f"# Twiggy memory: {user['display_name'] or 'you'}",
             f"_Built from {len(orders)} orders on {now().date().isoformat()}_", "",
             "## Profile",
             f"- Diet: {profile['diet']}; allergies: {', '.join(profile['allergens']) or 'none'}; city: {profile['city']}",
             f"- Default budget: Rs {profile['budget']}" if profile.get("budget") else "- No default budget", ""]
    if not orders:
        return "\n".join(lines + ["No orders yet."])
    places = Counter(o["restaurant_id"] for o in orders)
    dishes = Counter()
    spice = []
    for o in orders:
        for x in o["items"]:
            dishes[cat.base_name(x["name"])] += x["quantity"]
            if d := cat.dish(x["dish_id"]):
                spice.append(d["spice_level"])
    hours = Counter()
    for o in orders:
        h = datetime.fromisoformat(o["placed_at"]).astimezone(cat.IST).hour
        hours["breakfast" if h < 11 else "lunch" if h < 16 else "evening snacks" if h < 19 else
              "dinner" if h < 23 else "late night"] += 1
    totals = sorted(o["total"] for o in orders)
    lines += ["## Favourite restaurants"]
    lines += [f"- {cat.restaurant(rid)['name']} ({rid}): {n} orders" for rid, n in places.most_common(3) if cat.restaurant(rid)]
    lines += ["", "## Favourite dishes"] + [f"- {name}: {n} ordered" for name, n in dishes.most_common(5)]
    lines += ["", "## Habits",
              f"- Typical order: Rs {totals[len(totals) // 2]} (range Rs {totals[0]} to Rs {totals[-1]})",
              f"- Usually orders for: {', '.join(k for k, _ in hours.most_common(2))}",
              f"- Average spice level: {sum(spice) / len(spice):.1f} of 5" if spice else "- Spice: unknown"]
    return "\n".join(lines)


def maybe_refresh_memory(user_id: int) -> None:
    count = len(_placed(user_id))
    if count == 1 or count % MEMORY_EVERY == 0:
        db.table("memories").upsert({"user_id": user_id, "content": build_memory(user_id), "order_count": count,
                                     "updated_at": now().isoformat()}).execute()


def memory_text(user_id: int) -> str:
    rows = db.table("memories").select("content").eq("user_id", user_id).execute().data
    return rows[0]["content"] if rows else build_memory(user_id)


def get_my_preferences(user_id: int) -> Preferences:
    return Preferences(profile=Profile(**get_profile(user_id)), memory_markdown=memory_text(user_id),
                       usual=_usual(_placed(user_id)), recent_orders=list_orders(user_id, 5).orders)
