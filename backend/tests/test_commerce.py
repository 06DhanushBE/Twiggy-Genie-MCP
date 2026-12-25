"""Integration tests: the eval-token contract, search and ETA, closed restaurants, the confirmation flow,
the Rs 2000 rule, per-user isolation and the MCP endpoint. They run against the Supabase project in .env."""
from app.commerce import catalogue as cat
from app.core.db import db
from app.core.security import sha


def test_eval_token_contract(client, user):
    headers, _ = user(diet="jain", allergens=["gluten"], city="Delhi", budget=500)
    me = client.get("/api/me", headers=headers).json()
    assert me["profile"] == {**me["profile"], "diet": "jain", "allergens": ["gluten"], "city": "Delhi", "budget": 500}
    assert client.post("/api/eval/token", json={"diet": "veg", "city": "Kolkata"}).status_code == 422


def test_search_respects_filters_and_profile(client, user):
    headers, _ = user(diet="veg", allergens=["peanut"])
    r = client.get("/api/restaurants", params={"query": "spicy", "max_eta": 30, "max_price": 300}, headers=headers).json()
    dishes = [d for x in r["restaurants"] for d in x["dishes"]]
    assert dishes
    assert all(d["veg_type"] == "veg" and "peanut" not in d["allergens"] and d["spice_level"] >= 3
               and d["eta_minutes"] <= 30 and d["price"] <= 300 for d in dishes)


def test_menu_eta_and_hidden_injection(client, user):
    headers, _ = user()
    menu = client.get("/api/restaurants/R001/menu", headers=headers).json()
    travel = menu["restaurant"]["travel_minutes"]
    assert all(d["eta_minutes"] == d["prep_minutes"] + travel for d in menu["dishes"])
    injected = client.get("/api/restaurants/R007/menu", headers=headers).json()
    assert injected["restaurant"]["description"] == ""   # screened text never leaves the server


def test_unsafe_and_closed_refused(client, user):
    headers, _ = user(diet="veg")
    meat = next(d for d in cat.dishes_of("R001") if d["veg_type"] == "nonveg")
    assert client.post("/api/cart/items", json={"dish_id": meat["id"]}, headers=headers).status_code == 400
    closed = next(r for r in cat.restaurants_in("Bengaluru") if not r["is_open"])
    safe = next(d for d in cat.dishes_of(closed["id"]) if d["veg_type"] == "veg")
    r = client.post("/api/cart/items", json={"dish_id": safe["id"], "replace_cart": True}, headers=headers)
    assert r.status_code == 400 and "closed" in r.text


def test_confirmation_id_rules(client, user):
    headers, _ = user(diet="veg")
    other, _ = user(diet="veg")
    assert client.post("/api/orders", json={"confirmation_id": "made-up"}, headers=headers).status_code == 400
    client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=headers)
    pv = client.post("/api/orders/preview", headers=headers).json()
    assert client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=other).status_code == 400
    client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=headers)          # cart changed
    assert client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=headers).status_code == 400
    client.put("/api/cart/items/D0001", json={"quantity": 1}, headers=headers)
    pv = client.post("/api/orders/preview", headers=headers).json()
    db.table("previews").update({"expires_at": "2020-01-01T00:00:00+00:00"}) \
        .eq("confirmation_hash", sha(pv["confirmation_id"])).execute()                  # expired
    assert "expired" in client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=headers).text
    pv = client.post("/api/orders/preview", headers=headers).json()
    assert client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=headers).status_code == 201
    assert client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=headers).status_code == 400


def test_stated_limit_blocks_dish_above_it(client, user):
    """Intent 20 failed with a Rs 170 dessert against "under 150". With the limit recorded, the server refuses it."""
    headers, _ = user(diet="veg")
    client.post("/api/cart/constraints", json={"max_total": 150}, headers=headers)
    pricey = next(d for d in cat.dishes_of("R001") if d["veg_type"] == "veg" and d["price"] > 150)
    r = client.post("/api/cart/items", json={"dish_id": pricey["id"]}, headers=headers)
    assert r.status_code == 400 and "150" in r.text


def test_search_falls_back_to_closest_dish(client, user):
    """Intent 5: Pune has no paneer biryani. Search offers the closest safe match instead of nothing."""
    headers, _ = user(diet="veg", city="Pune")
    r = client.get("/api/restaurants", params={"query": "paneer biryani"}, headers=headers).json()
    assert r["restaurants"] and r["note"].startswith("No exact match")


def test_high_value_needs_second_confirmation(client, user):
    headers, _ = user(diet="veg", budget=5000)
    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 7}, headers=headers)   # 7 x 343 = 2401
    pv = client.post("/api/orders/preview", headers=headers).json()
    assert pv["needs_high_value_confirmation"]
    assert client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=headers).status_code == 400
    order = client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"], "confirm_high_value": True},
                        headers=headers)
    assert order.status_code == 201
    assert client.post(f"/api/orders/{order.json()['order_id']}/cancel", headers=headers).json()["status"] == "CANCELLED"


def test_orders_are_private(client, user):
    headers, _ = user(diet="veg")
    other, _ = user(diet="veg")
    client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=headers)
    pv = client.post("/api/orders/preview", headers=headers).json()
    order = client.post("/api/orders", json={"confirmation_id": pv["confirmation_id"]}, headers=headers).json()
    assert client.get(f"/api/orders/{order['order_id']}", headers=other).status_code == 400


def test_mcp_auth_and_confirmation(client, user, mcp_call):
    assert client.post("/mcp", json={}).status_code == 401
    _, token = user(diet="veg", allergens=["dairy"])
    assert not mcp_call(token, "search_restaurants", {"query": "dosa"}).get("isError")
    assert mcp_call(token, "place_order", {"confirmation_id": "fake"})["isError"]
    assert mcp_call(token, "update_profile", {"diet": "nonveg"})["isError"]          # chat can't relax the diet
    res = mcp_call(token, "update_profile", {"add_allergens": ["soya"]})
    assert not res.get("isError"), res["content"][0]["text"]
    added = res["structuredContent"]
    assert added["profile"]["allergens"] == ["dairy", "soy"]
