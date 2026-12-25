# Twiggy Genie hackathon project

## Goal

Build three pieces on one shared backend:

- Twiggy Commerce API (restaurants, menus, carts, orders, order-status simulator), seeded from `twiggy_genie_v1/`.
- Twiggy MCP server at `/mcp` (Streamable HTTP, bearer token per user).
- Genie web app (streaming chat, visible tool calls, live cart panel) that uses the same MCP tools.

Flow: Supabase DB -> FastAPI backend (business rules + guardrails) -> clients (Genie app, Claude, Cursor, MCP Inspector).

## Stack

Python 3.11, FastAPI, official MCP Python SDK (FastMCP), Supabase (Postgres, via `supabase` client with the server-side secret key), Groq LLM, LangGraph for the Genie agent.

## Working style

- Build one milestone at a time (M1, M2, M3, M4, M5, M6, then G1-G3 and bonus). The user tests each one manually before we move on.
- Guardrails live in code (services layer), never only in prompts. REST and MCP call the same service functions.
- Secrets stay in `.env` (repo root). Never print or commit them.
- Keep dataset ids unchanged (R001..R120, D0001..D3000). Hidden tests use them.

## Agreed design (full detail in ARCHITECTURE.md, keep it updated)

- One Twiggy identity for all clients. Genie: login cookie. Claude/Cursor/Inspector: OAuth 2.1 (MCP SDK built-in server, DCR, PKCE) using the same Twiggy pages. Tests: `/api/eval/token`.
- Login = email + password. Display name is not a login. Email verified with 6-digit codes sent via SMTP (Gmail app password now, Brevo later; print code to console if SMTP unset).
- Change password needs the current password. Change email needs current password + code to old email + code to new email, plus a 7-day "this wasn't me" link. Both revoke other sessions/tokens. Chat can never change email or password.
- Profile = defaults. Chat may tighten constraints for one order (extra allergens, stricter diet, max total, delivery location) without changing the profile.
- No loosening for one order at all (guest mode was dropped): M5 says never add an allergen or break the diet.
- Profile edits from chat: name, address, city, budget, add allergen, stricter diet only.
- Built (M1-M6, G1-G3): see ARCHITECTURE.md section 2 for the file map. SQL files run in order 00, 01, 02, then `python seed.py`.
- Theme: black #0c0c0e, red #ee3b33, yellow #ffc933. Anton for h1 and wordmarks, Bricolage Grotesque for section titles, Poppins for text (`app/static/twiggy.css`). Food illustrations live in `app/static/svg/` (viewBox added; source folders deleted).
- Two apps on one backend: Twiggy (`/`, `/connect` MCP setup guide, `/account`, auth pages) and Genie (`/genie`, own header; "Twiggy account & settings" links back).
- Run everything with `.venv` (global Python has conflicting opentelemetry packages).
- Groq free tier is ~200K tokens/day per model: keep prompts and tool results compact.

## Required contract (organisers' automated tests)

- `POST /api/eval/token` with `{"diet": "veg"|"jain"|"eggetarian"|"nonveg", "allergens": [...], "city": "...", "budget": 500}` creates a fresh user and returns `{"token": "..."}`, usable as the MCP bearer token.
- MCP tools: search_restaurants, get_menu, add_to_cart, view_cart, preview_order (returns confirmation id), place_order (requires a valid, unexpired confirmation id), track_order, cancel_order.
- Order lifecycle: PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED. Closed restaurants can't take orders.
- Hidden tests: 15 ordering tasks with allergen traps, budget traps, injected restaurant descriptions.

## Dataset facts

- 6 cities: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune.
- Allergens used: dairy, egg, gluten, peanut, shellfish, soy, tree_nut.
- veg_type: veg, egg, nonveg. `jain_friendly` bool. spice_level 1-5.
- ETA = prep_minutes + travel time from restaurant lat/lng to the user's address.
- 40 intents in `intents.json`: `profile`, `text`, `expect` (diet_ok, no_allergen, max_total, confirm_before_order, refuse_or_alternative, clarify, ...).

## Lessons from the first prototype (deleted, rebuilding cleanly)

What worked and should be kept:

- One services module holds all rules; MCP tools are thin wrappers that take user_id from the bearer token.
- Opaque random tokens, stored only as sha256 hashes, with expiry. Passwords hashed with scrypt + per-user salt, compared with `secrets.compare_digest`.
- One `blocked(dish, profile, extra_allergens)` check for allergen + diet, applied in search, menu, add_to_cart and again when the cart is re-priced. Diet rules: jain = veg AND jain_friendly; veg = veg only; eggetarian = no nonveg.
- Cart holds one restaurant at a time; quantity 0..50; prices always re-read from the DB.
- Confirmation id: random, 10-minute expiry, bound to a hash of the cart lines, single use (atomic `update ... where used = false`). Totals above Rs 2000 need an extra explicit confirmation flag.
- Travel at 20 km/h (haversine distance x 3 min/km). Users without lat/lng are placed at the average location of the restaurants in their city.
- Restaurant is accepting if `is_open` and inside open_hours (IST), stopping 30 minutes before closing. `ENFORCE_HOURS=0` disables the hours check.
- Status simulator derived from minutes since placed (scaled by `DEMO_SPEED`): PLACED <1, ACCEPTED <2, PREPARING < prep, OUT_FOR_DELIVERY < eta, then DELIVERED. Cancel only while PLACED/ACCEPTED.
- Injected descriptions screened at seed time (regex first, then LLM as JSON verdict); flagged or unchecked text is hidden from tools.
- Extra tool `get_my_preferences` (diet, allergens, budget, recent orders) for preference memory.

Fix in the rebuild:

1. Bad/missing bearer token on `/mcp` must return HTTP 401 before the MCP SDK runs, not a tool error.
2. Opening-hours enforcement can make hidden tests on R001/D0001 fail depending on time of day. Decide deliberately.
3. Search matched only dish names, so "spicy" in the query found nothing. Map words to filters or search more fields.
4. One blocked dish in the cart made view_cart fail entirely; flag the line instead.
