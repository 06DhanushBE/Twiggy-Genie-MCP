"""Profile schema and storage. Diet and allergens drive the guardrails, so they are cleaned here once."""
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.db import db
from app.core.security import now

CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai", "poona": "Pune"}

# Allergen names used in the dataset, plus common ways people write them.
ALLERGENS = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"]
ALLERGEN_ALIASES = {
    "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
    "milk": "dairy", "lactose": "dairy", "eggs": "egg",
    "wheat": "gluten", "soya": "soy", "soybean": "soy",
    "prawn": "shellfish", "prawns": "shellfish", "shrimp": "shellfish", "crab": "shellfish", "lobster": "shellfish",
    "tree nut": "tree_nut", "tree nuts": "tree_nut", "tree-nut": "tree_nut", "nuts": "tree_nut",
    "cashew": "tree_nut", "almond": "tree_nut", "walnut": "tree_nut", "pistachio": "tree_nut",
}

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
DIETS = ["veg", "jain", "eggetarian", "nonveg"]


def normalise_allergen(name: str) -> str:
    key = name.strip().lower()
    return ALLERGEN_ALIASES.get(key, key.replace(" ", "_"))


class Profile(BaseModel):
    diet: Diet
    allergens: list[str] = Field(default_factory=list, max_length=20)
    city: str
    address: str = Field("", max_length=300)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    budget: int | None = Field(None, gt=0, le=100_000, description="Default order budget in rupees")

    @field_validator("city")
    @classmethod
    def known_city(cls, v: str) -> str:
        key = v.strip().lower()
        city = CITY_ALIASES.get(key) or next((c for c in CITIES if c.lower() == key), None)
        if not city:
            raise ValueError(f"Twiggy delivers only in {', '.join(CITIES)}")
        return city

    @field_validator("allergens")
    @classmethod
    def clean_allergens(cls, v: list[str]) -> list[str]:
        # Unknown names are kept (lower-cased) rather than rejected, so a user's stated allergy is never dropped.
        return sorted({normalise_allergen(a) for a in v if a.strip()})

    @model_validator(mode="after")
    def lat_lng_together(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("give both lat and lng, or neither")
        return self


class ProfileError(ValueError):
    """A profile that validates as data but can't work for delivery. The message is safe to show."""


def check_location(profile: Profile) -> None:
    from app.commerce.catalogue import MAX_CITY_KM, km_from_city  # late import: catalogue loads the dataset
    if profile.lat is not None and profile.lng is not None:
        dist = km_from_city(profile.city, profile.lat, profile.lng)
        if dist > MAX_CITY_KM:
            raise ProfileError(f"Your location is {dist:.0f} km from {profile.city}. Pick the city you are in, "
                               "or clear latitude and longitude to use the city centre.")


def get_profile(user_id: int) -> dict | None:
    rows = db.table("profiles").select("*").eq("user_id", user_id).execute().data
    return rows[0] if rows else None


def save_profile(user_id: int, profile: Profile) -> dict:
    check_location(profile)
    row = {"user_id": user_id, **profile.model_dump(), "updated_at": now().isoformat()}
    return db.table("profiles").upsert(row).execute().data[0]
