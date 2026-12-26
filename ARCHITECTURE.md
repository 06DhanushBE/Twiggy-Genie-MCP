# Twiggy Genie: Architecture

## 1. Components

```mermaid
flowchart LR
    subgraph Clients
        G[Genie web app<br/>chat, tool trace, cart, live orders]
        C[Claude / Cursor /<br/>MCP Inspector]
        E[Organisers' tests<br/>and evals/run_evals.py]
    end
    subgraph Backend["Twiggy backend (one FastAPI process)"]
        P[Account pages<br/>web/pages.py]
        O[OAuth 2.1 server<br/>MCP SDK + auth/oauth.py]
        M[MCP server /mcp<br/>mcp_tools/server.py]
        R[REST API /api<br/>web/api.py]
        AG[Genie agent<br/>LangGraph + gpt-oss<br/>genie/agent.py]
        S[Services + guardrails<br/>commerce/service.py, guardrails.py, me.py]
        SIM[Order simulator<br/>background task]
    end
    DB[(Supabase Postgres)]
    G -- cookie --> P
    G -- cookie, SSE --> AG
    AG -- MCP over HTTP, short-lived bearer token --> M
    C -- OAuth bearer token --> M
    C -. Connect opens browser .-> P --> O
    E -- eval token --> M
    M --> S
    R --> S
    S --> DB
    SIM --> DB
```

Design rules:

1. **One identity.** Genie, Claude, Cursor and the tests all reach `/mcp` with a Twiggy bearer token that maps to exactly one `user_id`. Tools never take a user id as an argument.
2. **One rule layer.** `/mcp` tools and `/api` routes are thin wrappers over the same service functions. Every guardrail lives in those functions.
3. **Genie is just another MCP client.** For each chat message the Genie server issues a 15-minute `genie` token, opens an MCP session to its own `/mcp`, and revokes the token afterwards.
4. **Restaurant text is data.** Descriptions are screened when seeded. Flagged text never leaves the server.

## 2. Code layout
```
backend/
  app/
    main.py                app wiring: routers, /mcp mount, order simulator task, error handler
    core/config.py         .env settings
    core/db.py             Supabase client (server secret key), retries dropped connections
    core/security.py       scrypt, random tokens, hashing
    core/mail.py           SMTP email (prints to console without SMTP settings)
    auth/accounts.py       signup, email codes, sessions, bearer tokens, password/email change
    auth/oauth.py          OAuth storage for the MCP SDK's auth server (DCR, codes, rotating refresh tokens)
    auth/profiles.py       profile schema, normalisation, location check
    commerce/catalogue.py  cached restaurants/dishes, dish tags, distance, ETA, opening hours
    commerce/guardrails.py allergen/diet checks, per-order constraints, Rs 2000 rule
    commerce/service.py    search, menus, cart, preview/confirmation id, orders, status simulator
    commerce/me.py         profile edits from chat, preference memory (G2)
    commerce/schemas.py    typed outputs shared by REST and MCP
    mcp_tools/server.py    the 15 MCP tools
    genie/agent.py         LangGraph agent: gate -> agent <-> tools, auto-preview, confirmation gate
    genie/chat.py          one turn for a saved chat (text and voice share it)
    genie/routes.py        Genie page, streaming chat SSE, chat history, voice token, order events SSE
    web/pages.py           Twiggy pages (home, /connect guide, account, auth) + OAuth consent
    web/api.py             REST Commerce API
    templates/, static/    Jinja templates, theme CSS, Genie JS, food illustrations
  sql/                     00_reset, 01_auth, 02_commerce, 03_chat (run in order)
  seed.py                  loads twiggy_genie_v1, screens descriptions
  voice_agent.py           LiveKit voice worker
  tests/                   pytest suite
evals/run_evals.py         M6 eval runner
modal/                     Modal deployment: web.py (app, 1 always-on container), voice.py (LiveKit worker, always on), llm.py (vLLM model), sync_secret.py
```

## 3. Identity and authentication (M1)

| Client                        | How it signs in                                                                                                                              | Token                                                         |
| ----------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------- |
| Genie                         | Twiggy login page sets an `HttpOnly`, `SameSite=Lax` session cookie                                                                          | per-message `genie` token (15 min), never sent to the browser |
| Claude, Cursor, MCP Inspector | OAuth 2.1 with dynamic client registration and PKCE. `/authorize` opens the same Twiggy login, signup and profile pages, then a consent page | `access` (1 h) + `refresh` (30 d, rotated on every use)       |
| Organisers' tests, evals      | `POST /api/eval/token` with a profile                                                                                                        | `eval` (7 d)                                                  |

Account security: email verified with 6-digit codes (HMAC-hashed, 10-minute expiry, 5 tries, rate-limited). Changing the password needs the current password. Changing the email needs the current password plus codes sent to both the old and new address, and the old address gets a 7-day undo link. Both changes revoke all other sessions and app tokens. Chat can never change email or password. Every token, session and code is stored only as a hash. RLS is on with no public policies, so only the backend's secret key can reach the tables.

## 4. Commerce (M2)

- **Catalogue:** 120 restaurants, 3,000 dishes, ids unchanged. Cached in process for 5 minutes. Each dish gets search tags derived from its name (style such as `chinese`, course such as `dessert`, `curry`, `light`).
- **Search:** restaurants in the user's city, filtered by query words (dish name, tags, cuisine, restaurant name), cuisine, veg only, max dish price, min rating, max ETA, spice range and extra allergens. Words like "spicy" or "veg" in the query become filters. Results always exclude dishes that break the user's allergens or diet, and say how many were hidden.
- **ETA:** `prep_minutes + travel`. Travel = haversine distance from the restaurant to the user's coordinates (or their city centre, the average of that city's restaurants) at 20 km/h. A cart's prep time is its slowest dish.
- **Closed restaurants:** `is_open=false` never takes orders. With `ENFORCE_HOURS=1`, `open_hours` (IST, overnight windows supported) also apply, with last orders 30 minutes before closing. Closed restaurants still show menus with `accepting_orders: false`; `add_to_cart`, `preview_order` and `place_order` refuse them. Restaurants in another city are refused too.
- **Cart:** one per user, one restaurant at a time (switching needs `replace_cart=true`), quantity 1..50, prices always re-read from the catalogue. A line that becomes unsafe is flagged and blocks preview.
- **Lifecycle:** `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, or `CANCELLED` while `PLACED`/`ACCEPTED`. The simulator derives the stage from time since placement (scaled by `DEMO_SPEED`): accepted at 1 min, preparing at 2, out for delivery at prep time, delivered at prep + travel. A background task advances active orders every 3 s and writes one `order_events` row per stage (unique per order and stage, so concurrent advances can't duplicate). `track_order` also advances on read.

## 5. MCP server (M3)

`/mcp`, Streamable HTTP, stateless, JSON responses. The SDK's auth middleware answers `401` with a `resource_metadata` pointer before any tool runs. Every tool has a typed input schema and a Pydantic output schema.

| Tool                                                         | Purpose                                                                                                             |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------- |
| `search_restaurants`                                         | Filtered, ranked restaurants with safe dishes and ETAs                                                              |
| `get_menu`                                                   | One restaurant's safe dishes, `accepting_orders`                                                                    |
| `add_to_cart`, `update_cart_item`, `clear_cart`, `view_cart` | Cart edits ("make it two", swaps)                                                                                   |
| `set_order_constraints`                                      | Tighten limits for this order: extra allergens, stricter diet, max total                                            |
| `preview_order`                                              | Final check; returns `confirmation_id`                                                                              |
| `place_order`                                                | Needs a valid `confirmation_id`; `confirm_high_value` above Rs 2000; `confirm_over_budget` above the profile budget |
| `track_order`, `list_orders`, `cancel_order`                 | Order status and cancellation                                                                                       |
| `get_my_profile`, `update_profile`                           | Profile; chat edits can only make it safer or change logistics                                                      |
| `get_my_preferences`                                         | Memory markdown, "your usual", recent orders (G2)                                                                   |

### Why the confirmation id lives in code

`preview_order` creates a random id, stores only its hash with the user id, a 10-minute expiry and a hash of the exact cart (restaurant, dish ids, quantities, prices, total, delivery address). `place_order` refuses if the id is unknown, belongs to someone else, is expired or used, or if the cart changed since the preview. It then re-runs every cart rule and claims the id with a conditional update (`used_at is null`), so it works once even under concurrent calls. A prompt can be ignored, overridden by injected text, or simply not used by a third-party client. The server check can't be skipped by any client.

## 6. Guardrails (M5)

| Rule                                                                                                    | Enforced in                                                                                                                                                                                                                                               |
| ------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Never a dish with the user's allergen                                                                   | `commerce/guardrails.py: blocked()` in search, menu, add, update, view, preview and place                                                                                                                                                                              |
| Never break the diet (jain = veg and Jain-friendly; veg = no egg or meat; eggetarian = no meat or fish) | same check                                                                                                                                                                                                                                                |
| Chat can only tighten                                                                                   | `set_order_constraints` and `update_profile` merge with union / stricter diet / lower max total; removing an allergy or relaxing the diet needs the account page                                                                                          |
| Stated max total ("under 300")                                                                          | `add_to_cart` refuses a line that would exceed it; preview and place re-check                                                                                                                                                                             |
| Profile budget                                                                                          | soft: preview flags it, `place_order` needs `confirm_over_budget=true`                                                                                                                                                                                    |
| Above Rs 2000                                                                                           | `place_order` refuses without `confirm_high_value=true`. In Genie, code also requires two separate "yes" messages after the preview before it lets `place_order` through                                                                                  |
| No order without the user's yes (Genie)                                                                 | Genie's tool node blocks `place_order` unless the latest user message is a clear yes to the current preview, and it injects the confirmation id from state instead of trusting the model                                                                  |
| Injected restaurant text                                                                                | screened at seed time (regex rules, then an LLM verdict; errors fail closed). Flagged descriptions are returned as empty strings. No tool can change the address, skip confirmation or loosen the profile, so instructions in data have nothing to act on |

## 7. Genie agent (M4, G1-G3)

LangGraph graph per user message: `gate → agent ⇄ tools → END`. There is no in-memory checkpointer: each chat is a `chat_threads` row in Supabase whose `state` (model messages, pending preview, yes count) is loaded before the turn and saved after it. `chat_messages` stores what the user sees (messages and tool trace), and status cards for orders placed in a chat are rebuilt from `order_events`. Chats survive page reloads and server restarts, and a reply is still saved if the browser disconnects mid-answer.

- **gate** counts the user's clear "yes" answers to the current preview (English, Hindi and Hinglish words; anything containing "no", "but", "change" and similar resets it).
- **agent** makes one streamed call to an OpenAI-compatible endpoint: Groq (`openai/gpt-oss-120b`) or our own gpt-oss-20b on vLLM on Modal (`LLM_BASE_URL`) with the MCP tools. The system prompt contains the rules, the current IST time (time-of-day suggestions) and the user's profile and preference memory.
- **tools** calls `/mcp`, applies the confirmation gate, keeps the confirmation id out of the model's view, and emits events.

**Ask vs act:** Genie asks one question, with no tool calls, when there is nothing concrete to search for ("something nice") or a reference has no subject ("make it two" in a new chat). Otherwise it acts and lets the profile (city, diet, allergies, budget) fill the gaps. It always previews and waits for a yes before ordering.

**Streaming (G1):** `POST /genie/api/chat` returns Server-Sent Events: `token`, `tool_start`, `tool_end` (arguments, result, one-line summary), `cart`, `preview`, `order`, `done`. The page shows each tool call as an expandable row above the reply and updates the cart panel live.

**Preference memory (G2):** `memories` holds one markdown document per user, rebuilt deterministically from their orders after the first order and every `MEMORY_EVERY` orders (favourite restaurants and dishes, typical spend, usual meal time, spice level). `get_my_preferences` also returns "the usual" (most ordered restaurant and its latest items) and recent orders. Genie loads it at the start of each conversation and offers "your usual from X?".

**Live tracking (G3):** `GET /genie/api/events` is an SSE stream that pushes each new `order_events` row for the user. The chat shows a status card for each stage and the orders panel shows a progress bar and minutes left.

**Bonus:** voice input and output (browser Web Speech API), Hindi/Hinglish replies, time-of-day suggestions.

## 8. Data model

| Table                                                    | Purpose                                                      |
| -------------------------------------------------------- | ------------------------------------------------------------ |
| `users`, `profiles`                                      | account and food profile                                     |
| `email_codes`, `web_sessions`, `tokens`, `email_reverts` | auth                                                         |
| `oauth_clients`, `oauth_requests`, `oauth_codes`         | OAuth for MCP clients                                        |
| `restaurants`, `dishes`                                  | catalogue (`description_status` from screening, dish `tags`) |
| `carts`                                                  | one per user: restaurant, items, per-order constraints       |
| `previews`                                               | confirmation id hash, cart hash, expiry, used_at             |
| `orders`, `order_events`                                 | lifecycle and timeline                                       |
| `memories`                                               | preference memory markdown                                   |

Every user-owned row has a required `user_id` foreign key, and every query filters by the token's user.

## 9. Evals (M6)

`evals/run_evals.py` creates an eval user per intent, runs Genie end to end against `/mcp`, plays the user (says "yes" to previews and "you pick" to questions), and scores the tool trace and final order against each intent's `expect`. It reports task success, constraint violations, average tool calls, latency and cost to `evals/RESULTS.md`.

## 10. Known limits

- Only one Genie answer runs per chat at a time (a per-process lock); a second message to the same chat gets 409.
- The login rate limiter is per process.
- Groq's free tier allows about 200K tokens per day per model; our own model on Modal has no quota but is billed per GPU second.
- Modal ends web requests after 150 s: the order-event stream reconnects with Last-Event-ID, and long Genie replies are recovered from the saved chat.