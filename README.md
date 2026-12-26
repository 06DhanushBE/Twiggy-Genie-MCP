# Twiggy Genie

Twiggy is a food delivery app in six Indian cities that lets users order from any AI assistant. A user can say
_"order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"_ in Claude, Cursor or
Twiggy's own chat, and the order respects their diet, allergies and budget every time.

The project has three parts, served by one FastAPI backend:

| Part                           | What it does                                                                                                                                               |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Twiggy Commerce API**        | Restaurants, menus, carts, orders and an order-status simulator, seeded from the provided dataset                                                          |
| **Twiggy MCP server** (`/mcp`) | Remote MCP server over Streamable HTTP, with OAuth 2.1 sign-in per user and typed tools                                                                    |
| **Genie** (`/genie`)           | Twiggy's own ordering agent, built on the same MCP tools: streaming chat, tool-call trace, live cart, live order tracking, saved chats and real-time voice |

## Live deployment

|                 | URL                                                  |
| --------------- | ---------------------------------------------------- |
| Twiggy          | https://bedhanush1--twiggy.us-east.modal.run         |
| Genie           | https://bedhanush1--twiggy.us-east.modal.run/genie   |
| MCP endpoint    | https://bedhanush1--twiggy.us-east.modal.run/mcp     |
| MCP setup guide | https://bedhanush1--twiggy.us-east.modal.run/connect |
| API docs        | https://bedhanush1--twiggy.us-east.modal.run/docs    |

Design and reasoning: [ARCHITECTURE.md](ARCHITECTURE.md).

## Getting a test token

```bash
curl -X POST https://bedhanush1--twiggy.us-east.modal.run/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "..."}
```

Each call creates a fresh user with that profile. Use the token as the MCP bearer token
(`Authorization: Bearer <token>` on `/mcp`); it is valid for 7 days.

- `diet`: `veg`, `jain`, `eggetarian` or `nonveg`
- `city`: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai or Pune

Quick check with MCP Inspector:

```bash
npx @modelcontextprotocol/inspector --cli https://bedhanush1--twiggy.us-east.modal.run/mcp --transport http \
  --header "Authorization: Bearer <token>" --method tools/list
```

## Connecting an MCP client

- **Claude (web or desktop):** Customize → Connectors → Add custom connector. Server URL
  `https://bedhanush1--twiggy.us-east.modal.run/mcp`, sign-in method **OAuth**, OAuth client
  **Automatic registration (DCR)**. Click **Connect**, sign in or sign up on the Twiggy page, set your food profile
  and click **Allow**. Under Tool permissions, set the read tools to **Always allow**.
- **Cursor:** add `{"mcpServers": {"twiggy": {"url": "https://bedhanush1--twiggy.us-east.modal.run/mcp"}}}` to
  `.cursor/mcp.json`, then click **Login** in Settings → MCP.
- **MCP Inspector:** transport Streamable HTTP, URL `/mcp`, then either **Open Auth Settings** for OAuth or a bearer
  token from `/api/eval/token`.

## MCP tools

All tools have typed input and output schemas. The user always comes from the bearer token, never from arguments.

| Tool                                                         | Purpose                                                                                                              |
| ------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------- |
| `search_restaurants`                                         | Open restaurants and dishes the user can safely eat; filters for cuisine, veg, price, rating, spice and delivery ETA |
| `get_menu`                                                   | One restaurant's menu, filtered for the user's diet and allergies, with `accepting_orders`                           |
| `add_to_cart`, `update_cart_item`, `clear_cart`, `view_cart` | Build and edit the cart (one restaurant per order)                                                                   |
| `set_order_constraints`                                      | Limits for this order only ("no peanuts", "under 300"); they can only tighten the profile                            |
| `preview_order`                                              | Final check; returns a confirmation id, total, ETA and delivery address                                              |
| `place_order`                                                | Places the order; requires a valid, unexpired confirmation id                                                        |
| `track_order`, `list_orders`, `cancel_order`                 | Order status PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED; cancel while PLACED or ACCEPTED           |
| `get_my_profile`, `update_profile`                           | The user's profile; chat can only make it safer                                                                      |
| `get_my_preferences`                                         | Preference memory and the user's usual order                                                                         |

## Requirements

| Requirement                     | Implementation                                                                                                                                                                                                                                                                                      |
| ------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **M1** Auth and profile         | Email and password sign-up with email verification codes, login, password and email change, OAuth 2.1 for MCP clients. Profile with address, diet (veg, eggetarian, Jain, non-veg), allergens and default budget. Every cart, order and chat belongs to one user. (`app/auth/`, `app/web/pages.py`) |
| **M2** Commerce API             | Search with cuisine, veg, price, rating and ETA filters; ETA = prep time + haversine travel time at 20 km/h; menus, carts and the full order lifecycle driven by a background simulator. Closed restaurants and restaurants in other cities can't take orders. (`app/commerce/`, `app/web/api.py`)  |
| **M3** MCP server               | 15 typed tools at `/mcp`, OAuth 2.1 with dynamic client registration and PKCE, verified in Claude web and MCP Inspector. `place_order` only succeeds with a valid, unexpired, unused confirmation id for the same cart. (`app/mcp_tools/server.py`, `app/auth/oauth.py`)                            |
| **M4** Genie agent              | LangGraph agent on the same MCP tools. Handles multi-turn edits ("make it two", "swap the paneer for something less spicy"), asks one clarifying question when a request is ambiguous, and always shows a preview and waits for "yes". (`app/genie/`)                                               |
| **M5** Guardrails in code       | Allergen and diet checks on every search, menu, cart change, preview and order; a second confirmation above ₹2,000; restaurant text screened for prompt injection. (`app/commerce/guardrails.py`, `app/commerce/service.py`, `app/genie/agent.py`)                                                  |
| **M6** Evals                    | `evals/run_evals.py` runs the sample intents end to end and reports task success, constraint violations, tool calls, latency and cost. Results below.                                                                                                                                               |
| **G1** Streaming and tool trace | Replies stream over SSE; each tool call appears as an expandable row with its arguments and result.                                                                                                                                                                                                 |
| **G2** Preference memory        | A per-user memory rebuilt from past orders; Genie offers "your usual from …?". Shown on the account page.                                                                                                                                                                                           |
| **G3** Live order tracking      | Order status changes are pushed into the chat and the orders panel over SSE.                                                                                                                                                                                                                        |
| **Bonus**                       | Real-time voice ordering, speech in and out (LiveKit with Deepgram and Inworld); Hindi and Hinglish; suggestions based on time of day.                                                                                                                                                              |
| **Engineering**                 | Deployed on Modal; 34 automated tests (`backend/tests`); this README and ARCHITECTURE.md.                                                                                                                                                                                                           |

## Guardrails

- **Allergens and diet:** dishes with the user's allergens or outside their diet are never returned by search or
  menus, and `add_to_cart`, `update_cart_item`, `preview_order` and `place_order` refuse them. Jain means vegetarian
  and Jain-friendly; vegetarian excludes egg and meat; eggetarian excludes meat and fish.
- **Chat can only tighten the rules:** limits stated in chat ("no peanuts", "I'm vegetarian today", "under 300")
  apply to that order only. Removing an allergy or relaxing the diet is only possible on the account page.
- **Confirmation id:** `place_order` requires an unexpired, unused confirmation id from `preview_order`, for the same
  user and the same cart. Above ₹2,000 it also requires `confirm_high_value=true`, which Genie sets only after the
  user says "yes" a second time.
- **Prompt injection:** restaurant descriptions are screened when the data is loaded (rules first, then a model
  verdict; any error counts as flagged). Flagged text is never returned to any model, and no tool lets restaurant
  text change the address, skip confirmation or loosen the profile.

## Evaluation results

Intents 1–25 from `intents.json`, each run end to end through Genie against the live `/mcp`, with a fresh user
per intent created through `/api/eval/token`. Model: gpt-oss-20b served with vLLM on Modal (one H100).

| Metric                         | Result                                                                           |
| ------------------------------ | -------------------------------------------------------------------------------- |
| Task success                   | **25 / 25 (100%)**                                                               |
| Constraint violations          | **0**                                                                            |
| Average tool calls per intent  | 5.2                                                                              |
| Latency per intent (all turns) | mean 43 s, median 37 s, max 187 s (the first intent includes the model start-up) |
| LLM calls and tokens           | 179 calls; 470,319 input and 11,334 output tokens                                |
| Cost                           | $1.19 total, $0.048 per intent (GPU time)                                        |

Constraint violations counted: an allergen dish added to a cart, the diet broken, an order placed without a "yes",
an order above ₹2,000 without a second "yes", or an order total above the stated limit.

Per-intent table: [evals/RESULTS.md](evals/RESULTS.md). Full transcripts and tool calls: `evals/results.json`.
An earlier run on Groq is kept for comparison in `evals/RESULTS_groq.md`.

### Eval failures and what changed

1. **Intent 20, "a dessert under 150": the agent ordered a ₹170 dessert.** The model filtered dishes by price but
   never recorded the order limit, so the server had nothing to enforce.
   **Fix:** Genie now detects a stated price limit ("under 150", "budget of ₹400") in code and records it with
   `set_order_constraints`, so the server refuses anything above it. Mumbai has no safe dessert under ₹150 for this
   profile, and Genie now says so instead of ordering.
2. **Intent 5, "order 10 paneer biryanis for the office": the agent never ordered.** The model invented limits the
   user never stated, and Pune has no paneer biryani, so every search came back empty.
   **Fix:** Genie drops an order limit the user never said, and search falls back to the closest safe dish when the
   exact one doesn't exist. The order now goes through, with the ₹2,000 second confirmation.

Both fixes are marked `EVAL FIX` in the code and covered by tests. The transcripts before the fixes are in
`evals/failure_intent20_before_fix.json` and `evals/failure_intent5_before_fix.json`.

### Reproducing the evals

```bash
python evals/run_evals.py --limit 25 --base-url https://bedhanush1--twiggy.us-east.modal.run
```

`--all` runs all 40 intents, `--ids 1 5 20` runs specific ones and `--resume` continues an interrupted run.

## Walkthrough

### Why the confirmation id lives in code

`preview_order` creates a random id and stores only its hash, with the user id, a 10-minute expiry and a hash of the
exact cart (restaurant, dishes, quantities, prices, total and delivery address). `place_order` refuses the order
unless the id belongs to this user, is unexpired and unused, and the cart is unchanged; it then claims the id with a
conditional update, so it works exactly once even under concurrent calls. A prompt can be ignored, overridden by
injected text, or not used at all by a third-party MCP client. A server-side check can't be skipped by any client.
(`app/commerce/service.py`, comment above `preview_order`.)

### How Genie decides to ask or act

Genie asks one short question, with no tool calls, only when there is nothing concrete to search for ("something
nice") or a reference has no subject ("make it two" in a new chat). Otherwise it acts, and the profile fills the
gaps (city, diet, allergies, budget). Ordering itself is decided in code, not by the model: after every cart change
Genie creates the preview automatically, and `place_order` is let through only after the user's clear "yes" to that
preview, or two separate yeses above ₹2,000. The confirmation id comes from Genie's state, never from the model.
(`app/genie/agent.py`, comment above `gate`.)

### One eval failure and what changed

See [Eval failures and what changed](#eval-failures-and-what-changed): intent 20 ordered a ₹170 dessert for
"under 150"; the stated limit is now recorded in code and enforced by the server.

## Architecture

```
Clients: Genie (browser) · Claude / Cursor / MCP Inspector · automated tests
                 │ login cookie        │ OAuth bearer token     │ eval token
                 ▼                     ▼                        ▼
        ┌──────────────────────── FastAPI backend ────────────────────────┐
        │ Pages + OAuth consent   REST API /api   MCP server /mcp   Genie │
        │                 └───────── commerce + guardrails ─────────┘     │
        └───────────────────────────────┬─────────────────────────────────┘
                                         ▼
                               Supabase (Postgres)
```

Genie connects to `/mcp` exactly like Claude or Cursor, with a short-lived token for each message, so every rule
applies to every client. See [ARCHITECTURE.md](ARCHITECTURE.md) for the data model, OAuth flow and agent design.

## Tech stack

FastAPI · official MCP Python SDK (Streamable HTTP, OAuth 2.1) · Supabase Postgres · LangGraph · gpt-oss models
(vLLM on Modal, or Groq) · LiveKit Agents for voice · server-rendered pages with vanilla JavaScript · Modal for hosting.

## Code map

```
backend/
  app/main.py            app setup: routers, /mcp, order simulator
  app/core/              settings, database client, hashing and tokens, email
  app/auth/              accounts, email codes, food profile, OAuth for MCP clients
  app/commerce/          catalogue and ETA, guardrails, cart / preview / orders, preference memory, schemas
  app/mcp_tools/         the MCP server and its tools
  app/genie/             agent graph, saved chats, Genie routes (chat, history, voice, live events)
  app/web/               Twiggy pages and OAuth consent, REST Commerce API
  app/templates, static  HTML, CSS, JavaScript, illustrations
  sql/                   database schema (run in order)
  seed.py                loads the dataset and screens restaurant descriptions
  voice_agent.py         real-time voice worker
  tests/                 unit and integration tests
evals/run_evals.py       evaluation runner
modal/                   deployment: web.py (app), voice.py (voice worker), llm.py (model server)
```

## Running locally

Requirements: Python 3.11+, a Supabase project, and either a Groq API key or the Modal model endpoint. LiveKit
(voice) and SMTP (email codes) are optional; without SMTP, codes are printed in the server log.

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r backend/requirements.txt pytest     # Windows paths shown
cp .env.example .env                                                         # then fill it in
```

1. In the Supabase SQL editor, run `backend/sql/00_reset.sql`, `01_auth.sql`, `02_commerce.sql` and `03_chat.sql`.
2. From `backend/`: `python seed.py` (loads 120 restaurants and 3,000 dishes, flags 8 injected descriptions).
3. From `backend/`: `uvicorn app.main:app --port 8000`, then open http://127.0.0.1:8000.
4. Tests, from `backend/`: `python -m pytest` (34 tests).
5. Voice: `pip install -r backend/requirements-voice.txt`, then `python voice_agent.py dev` from `backend/`.

## Deployment

The app runs on Modal as three services:

| Service          | Runs                                                                       | Scaling                                                              |
| ---------------- | -------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| `modal/web.py`   | Twiggy pages, REST API, `/mcp`, OAuth, Genie and the order simulator       | One container, always on, so MCP clients never wait for a cold start |
| `modal/voice.py` | The real-time voice worker                                                 | One container, always on                                             |
| `modal/llm.py`   | gpt-oss-20b on vLLM, an OpenAI-compatible endpoint protected by an API key | One GPU, scales to zero when idle                                    |

```bash
modal token new                     # once
python modal/sync_secret.py         # copies the required .env values into Modal secrets
modal deploy modal/web.py
modal deploy modal/voice.py
modal deploy modal/llm.py
```
