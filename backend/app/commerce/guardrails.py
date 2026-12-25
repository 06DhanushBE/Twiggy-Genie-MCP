"""M5 guardrails. Every path that shows, adds, previews or places a dish goes through these checks.

Constraints for an order = the user's profile, tightened by anything stated in chat for this order.
Chat can only tighten (more allergens, stricter diet, lower max total). Nothing here can loosen the profile.
"""
from datetime import timedelta

from app.auth.profiles import normalise_allergen
from app.commerce.schemas import Constraints
from app.core.security import now, parse_time

HIGH_VALUE = 2000                         # rupees; above this place_order needs a second explicit confirmation
CONSTRAINT_TTL = timedelta(hours=6)       # per-order constraints are forgotten after this
DIET_RANK = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}


class Refused(Exception):
    """A rule said no. The message is safe to show the user and tells the agent what to do next."""


def stricter_diet(a: str, b: str | None) -> str:
    return b if b and DIET_RANK[b] > DIET_RANK[a] else a


def diet_problem(diet: str, dish: dict) -> str | None:
    if diet == "jain" and not (dish["veg_type"] == "veg" and dish["jain_friendly"]):
        return "not Jain-friendly"
    if diet == "veg" and dish["veg_type"] != "veg":
        return "not vegetarian" if dish["veg_type"] == "nonveg" else "contains egg (not vegetarian)"
    if diet == "eggetarian" and dish["veg_type"] == "nonveg":
        return "contains meat or fish (not eggetarian)"
    return None


def blocked(dish: dict, c: Constraints) -> str | None:
    """Why this user must not get this dish for this order, or None."""
    bad = sorted(set(dish["allergens"]) & set(c.allergens))
    if bad:
        return f"contains {', '.join(bad)} (your allergy)"
    return diet_problem(c.diet, dish)


def live_order_constraints(cart: dict | None) -> dict:
    stored = (cart or {}).get("constraints") or {}
    if stored.get("set_at") and now() - parse_time(stored["set_at"]) > CONSTRAINT_TTL:
        return {}
    return stored


def effective(profile: dict, cart: dict | None) -> Constraints:
    extra = live_order_constraints(cart)
    return Constraints(
        diet=stricter_diet(profile["diet"], extra.get("diet")),
        allergens=sorted(set(profile["allergens"]) | set(extra.get("allergens", []))),
        max_total=extra.get("max_total"),
        budget=profile.get("budget"),
    )


def tighten(current: dict, allergens: list[str], diet: str | None, max_total: int | None) -> dict:
    """Merge newly stated limits into the per-order constraints. Never loosens."""
    out = dict(current)
    out["allergens"] = sorted(set(out.get("allergens", [])) | {normalise_allergen(a) for a in allergens if a.strip()})
    if diet:
        if diet not in DIET_RANK:
            raise Refused("diet must be one of veg, jain, eggetarian, nonveg")
        out["diet"] = stricter_diet(out.get("diet") or "nonveg", diet)
    if max_total is not None:
        if max_total <= 0:
            raise Refused("max_total must be a positive number of rupees")
        out["max_total"] = min(max_total, out["max_total"]) if out.get("max_total") else max_total
    out["set_at"] = now().isoformat()
    return out
