"""Read-only catalogue (restaurants + dishes), cached in memory, plus distance, ETA and opening hours."""
import re
import threading
import time
from datetime import datetime
from math import asin, ceil, cos, radians, sin, sqrt
from zoneinfo import ZoneInfo

from app.core.config import ENFORCE_HOURS
from app.core.db import db

IST = ZoneInfo("Asia/Kolkata")
KMH = 20                    # rider speed -> 3 minutes per km
LAST_ORDER_MINUTES = 30     # kitchens stop taking orders this long before closing
CACHE_SECONDS = 300

# ---------- dish tags (search helpers derived from the dish name) ----------

STYLE = {
    "south indian": ["Idli Sambar", "Masala Dosa", "Medu Vada", "Mysore Masala Dosa", "Rava Upma", "Lemon Rice",
                     "Chettinad Chicken", "Veg Thali (Coastal)"],
    "north indian": ["Aloo Paratha", "Butter Chicken", "Chole Bhature", "Dal Makhani", "Jeera Rice", "Kadai Paneer",
                     "Paneer Butter Masala", "Rogan Josh"],
    "chinese": ["Chilli Paneer", "Kung Pao Chicken", "Schezwan Fried Rice", "Veg Hakka Noodles", "Veg Manchurian",
                "Egg Fried Rice"],
    "street food": ["Bhel Puri", "Dabeli", "Pani Puri", "Pav Bhaji", "Vada Pav", "Chicken Kathi Roll", "Sprouts Chaat"],
    "healthy": ["Grilled Chicken Bowl", "Millet Khichdi", "Paneer Tikka Salad", "Quinoa Salad", "Sprouts Chaat"],
    "seafood": ["Crab Masala", "Fish Fry", "Prawn Curry"],
    "biryani": ["Egg Biryani", "Hyderabadi Chicken Biryani", "Mutton Biryani", "Paneer Biryani", "Veg Dum Biryani"],
    "desserts": ["Chocolate Brownie", "Fruit Custard", "Gulab Jamun", "Rasmalai", "Peanut Chikki"],
}
COURSE = {
    "dessert sweet": ["Chocolate Brownie", "Fruit Custard", "Gulab Jamun", "Rasmalai", "Peanut Chikki"],
    "curry gravy": ["Butter Chicken", "Prawn Curry", "Kadai Paneer", "Paneer Butter Masala", "Rogan Josh",
                    "Dal Makhani", "Chettinad Chicken", "Crab Masala"],
    "rice": ["Jeera Rice", "Lemon Rice", "Egg Fried Rice", "Schezwan Fried Rice"],
    "breakfast tiffin": ["Idli Sambar", "Masala Dosa", "Medu Vada", "Mysore Masala Dosa", "Rava Upma", "Aloo Paratha"],
    "snack chaat": ["Bhel Puri", "Dabeli", "Pani Puri", "Pav Bhaji", "Vada Pav", "Sprouts Chaat", "Medu Vada"],
    "light": ["Idli Sambar", "Rava Upma", "Millet Khichdi", "Quinoa Salad", "Paneer Tikka Salad", "Sprouts Chaat",
              "Fruit Custard", "Lemon Rice", "Jeera Rice"],
    "salad": ["Quinoa Salad", "Paneer Tikka Salad"],
    "meal thali": ["Veg Thali (Coastal)", "Chole Bhature"],
    "roll wrap": ["Chicken Kathi Roll"],
    "noodles": ["Veg Hakka Noodles"],
    "bowl": ["Grilled Chicken Bowl"],
    "starter": ["Chilli Paneer", "Veg Manchurian", "Fish Fry", "Kung Pao Chicken"],
}
_SIZE = re.compile(r"\s*\((Combo|Large|Regular|Special)\)$")


def base_name(name: str) -> str:
    return _SIZE.sub("", name)


def dish_tags(name: str) -> list[str]:
    base = base_name(name)
    tags = {style for style, names in STYLE.items() if base in names}
    for words, names in COURSE.items():
        if base in names:
            tags.update(words.split())
    return sorted(tags)


# ---------- cache ----------

_lock = threading.Lock()
_cache: dict = {"at": 0.0}


def _fetch_all(table: str) -> list[dict]:
    rows, start = [], 0
    while True:
        page = db.table(table).select("*").order("id").range(start, start + 999).execute().data
        rows += page
        if len(page) < 1000:
            return rows
        start += 1000


def _load() -> dict:
    with _lock:
        if time.time() - _cache["at"] > CACHE_SECONDS:
            restaurants = {r["id"]: r for r in _fetch_all("restaurants")}
            dishes = {d["id"]: d for d in _fetch_all("dishes")}
            by_restaurant: dict[str, list[dict]] = {}
            for d in dishes.values():
                by_restaurant.setdefault(d["restaurant_id"], []).append(d)
            centres = {}
            for city in {r["city"] for r in restaurants.values()}:
                pts = [(r["lat"], r["lng"]) for r in restaurants.values() if r["city"] == city]
                centres[city] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
            _cache.update(at=time.time(), restaurants=restaurants, dishes=dishes, by_restaurant=by_restaurant,
                          centres=centres)
        return _cache


def restaurant(restaurant_id: str) -> dict | None:
    return _load()["restaurants"].get(restaurant_id.strip().upper())


def dish(dish_id: str) -> dict | None:
    return _load()["dishes"].get(dish_id.strip().upper())


def restaurants_in(city: str) -> list[dict]:
    return [r for r in _load()["restaurants"].values() if r["city"] == city]


def dishes_of(restaurant_id: str) -> list[dict]:
    return _load()["by_restaurant"].get(restaurant_id, [])


def safe_description(r: dict) -> str:
    """Screened text only. Flagged descriptions never leave the server."""
    return r["description"] if r["description_status"] == "approved" else ""


# ---------- geography and ETA ----------

def km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    lat1, lng1, lat2, lng2 = map(radians, (lat1, lng1, lat2, lng2))
    return 12742 * asin(sqrt(sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2))


MAX_CITY_KM = 40  # a delivery point further than this from the city centre is not in that city


def km_from_city(city: str, lat: float, lng: float) -> float:
    return km(lat, lng, *_load()["centres"][city])


def delivery_point(profile: dict) -> tuple[float, float]:
    """The user's coordinates if they are in their city, else the city centre."""
    centre = _load()["centres"][profile["city"]]
    lat, lng = profile.get("lat"), profile.get("lng")
    if lat is not None and lng is not None and km(lat, lng, *centre) <= MAX_CITY_KM:
        return lat, lng
    return centre


def distance_km(r: dict, profile: dict) -> float:
    return km(*delivery_point(profile), r["lat"], r["lng"])


def travel_minutes(r: dict, profile: dict) -> int:
    return max(1, ceil(distance_km(r, profile) * 60 / KMH))


# ---------- opening hours ----------

def accepting(r: dict, at: datetime | None = None) -> tuple[bool, str | None]:
    """(accepting orders?, reason if not). is_open=false always wins; hours apply when ENFORCE_HOURS."""
    if not r["is_open"]:
        return False, "closed today"
    if not ENFORCE_HOURS:
        return True, None
    start, end = (int(t[:2]) * 60 + int(t[3:]) for t in r["open_hours"].split("-"))
    t = (at or datetime.now(IST)).astimezone(IST)
    minute = t.hour * 60 + t.minute
    window = (end - start) % 1440 or 1440
    if (minute - start) % 1440 < window - LAST_ORDER_MINUTES:
        return True, None
    return False, f"not taking orders now (hours {r['open_hours']} IST, last order {LAST_ORDER_MINUTES} min before closing)"
