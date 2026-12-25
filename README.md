# Twiggy Genie

Food ordering from any AI assistant, built on one FastAPI backend:

- **Twiggy Commerce API**: restaurants, menus, carts, orders and an order-status simulator, seeded from `twiggy_genie_v1/`.
- **Twiggy MCP server** at `/mcp`: Streamable HTTP, OAuth 2.1 per user (Claude, Cursor, MCP Inspector), plus eval tokens.
- **Genie** at `/genie`: Twiggy's own agent (LangGraph + Groq) that orders through the same MCP tools, with streamed
  replies, a readable tool-call trace, a live cart, live order tracking, saved chats and real-time voice (LiveKit).

Live demo: `https://YOUR-HOST` · Setup guide for MCP clients: `https://YOUR-HOST/connect` · Design: [ARCHITECTURE.md](ARCHITECTURE.md)

## Get a test token (for automated tests)

```bash
curl -X POST https://YOUR-HOST/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "..."}
```

Each call creates a fresh user with that profile. Send the token as `Authorization: Bearer <token>` to
`https://YOUR-HOST/mcp`; it is valid for 7 days. `diet` is `veg`, `jain`, `eggetarian` or `nonveg`; `city` is one of
Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune.

```bash
npx @modelcontextprotocol/inspector --cli https://YOUR-HOST/mcp --transport http \
  --header "Authorization: Bearer <token>" --method tools/list
```

## Connect a real MCP client

- **Claude (web or desktop):** Customize → Connectors → Add custom connector. URL `https://YOUR-HOST/mcp`, sign-in
  method **OAuth**, OAuth client **Automatic registration (DCR)**. Click Connect: the Twiggy login/signup page opens,
  you set up your food profile and click Allow. Then set the read tools to **Always allow** under Tool permissions.
- **Cursor:** add `{"mcpServers": {"twiggy": {"url": "https://YOUR-HOST/mcp"}}}` to `.cursor/mcp.json`, then Login.
- **MCP Inspector:** transport Streamable HTTP, URL `/mcp`, "Open Auth Settings" for OAuth or a bearer token.

The `/connect` page in the app shows the same steps.

## Requirements checklist

| Requirement                     | Where                                                                                                                                                                                                             |
| ------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `POST /api/eval/token` contract | `app/main.py`, `app/auth/accounts.py`                                                                                                                                                                             |
| M1 auth and profile             | Email + password with email codes, password/email change, OAuth for MCP clients, profile with diet, allergens, city, address, budget (`app/auth/`, `app/web/pages.py`)                                            |
| M2 commerce API                 | `/api/restaurants`, `/api/restaurants/{id}/menu`, `/api/cart`, `/api/orders/preview`, `/api/orders`, `/api/orders/{id}`, `/api/orders/{id}/cancel`; docs at `/docs` (`app/commerce/service.py`, `app/web/api.py`) |
| M3 MCP server                   | 15 typed tools (input and output schemas) at `/mcp`, OAuth 2.1 + DCR + PKCE (`app/mcp_tools/server.py`, `app/auth/oauth.py`); tested in Claude web and MCP Inspector                                              |
| M4 Genie agent                  | `/genie`: multi-turn edits, one clarifying question, preview then "yes" (`app/genie/`)                                                                                                                            |
| M5 guardrails in code           | `app/commerce/guardrails.py`, `app/commerce/service.py`, Genie's confirmation gate in `app/genie/agent.py`                                                                                                        |
| M6 evals                        | `evals/run_evals.py`, results below                                                                                                                                                                               |
| G1 streaming + tool trace       | SSE chat stream with expandable tool rows                                                                                                                                                                         |
| G2 preference memory            | `memories` table, `get_my_preferences`, "your usual" in Genie, shown on the account page                                                                                                                          |
| G3 live tracking                | SSE order events pushed into the chat and the orders panel                                                                                                                                                        |
| Bonus                           | Real-time voice in and out (LiveKit + Deepgram + Inworld), Hindi/Hinglish, time-of-day suggestions                                                                                                                |
| Engineering                     | Render deployment (`render.yaml`), tests (`backend/tests`), this README, ARCHITECTURE.md                                                                                                                          |

## Guardrails (in code)

- Dishes with the user's allergens, or outside their diet, are never returned by search or menus and are refused by
  `add_to_cart`, `update_cart_item`, `preview_order` and `place_order`.
- What the user says in chat can only tighten the rules for one order ("no peanuts", "I'm vegetarian today",
  "under 300"). Removing an allergy or relaxing the diet is only possible on the account page.
- `place_order` needs an unexpired, unused confirmation id from `preview_order`, for the same user and the same cart.
  Above Rs 2000 it also needs `confirm_high_value=true`; Genie allows that only after a second "yes".
- Restaurant descriptions with injected instructions are flagged at seed time (rules, then an LLM verdict; errors fail
  closed) and are never shown to any model.

## Evals

**Latest run: 24 of the first 25 intents, all through Genie end to end against `/mcp`.**

| Metric | Value |
|---|---|
| Task success | 23/24 (96%) |
| Constraint violations | 1 (intent 20: a Rs 170 dessert for "under 150"; fixed afterwards, see below) |
| Average tool calls per intent | 5.0 |
| Latency per intent, all turns | mean 138 s, p50 125 s, max 469 s (mostly waiting on Groq free-tier limits of 8,000 tokens/min) |
| LLM calls / tokens | 170 calls, 482,909 in, 10,524 out |
| Cost at Groq list prices | $0.20 total, $0.008 per intent (paid $0 on the free tier) |
| Models | gpt-oss-120b (10 intents), gpt-oss-20b (11), qwen3.8-27b (3): each free-tier model allows 200K tokens/day |
| Not yet run | intent 24 (daily quota). `--ids 20 24` reruns intent 20 on the fixed code and finishes the set |

The run spans the fixes: intents 5, 16 and 19 ran after them, the others before. Intent 5 failed before the fix and
passed after it (both transcripts are kept).
Honest notes: "refuse or alternative" passes whenever no unsafe dish was ever added, which the server already
guarantees, so it measures the guardrail more than the wording. Latency is dominated by rate-limit waits.

### Eval failures and what changed

1. **Intent 5, "order 10 paneer biryanis for the office" (Pune, budget 500): never ordered, so the Rs 2000 double
   check was never reached.** The model invented limits the user never stated (`max_total=400`, `max_price=400`,
   `max_eta=30`), and Pune has no paneer biryani, so every search came back empty and it kept asking.
   *Fix:* Genie drops a `max_total` the user never said (code, `app/genie/agent.py`); search falls back to the
   closest safe dish when the exact one doesn't exist (`app/commerce/service.py`); the prompt says not to invent
   limits. *After:* PASS. Before-fix transcript: `evals/failure_intent5_before_fix.json`.
2. **Intent 20, "a dessert under 150": ordered a Rs 170 dessert** (the one violation). The model filtered by dish
   price but never recorded the order limit, so the server had nothing to enforce. *Fix:* Genie now detects a stated
   price limit ("under 150", "budget of Rs 400") in code and records it with `set_order_constraints`, so the server
   refuses anything above it. Covered by tests. Before-fix transcript: `evals/failure_intent20_before_fix.json`.
   Its after-fix rerun is waiting for quota (`--ids 20`).

Run against a running server (`--resume` continues an interrupted run):

```bash
.venv/Scripts/python evals/run_evals.py --limit 25     # Windows: .venv\Scripts\python.exe
```

Full table and transcripts: [evals/RESULTS.md](evals/RESULTS.md), `evals/results.json`.

## Code map

```
backend/
  app/main.py            app wiring: routers, /mcp mount, order simulator, error handler
  app/core/              settings, Supabase client (with retry), hashing/tokens, email
  app/auth/              accounts + email codes, food profile, OAuth storage for MCP clients
  app/commerce/          catalogue + ETA, guardrails, cart/preview/orders service, memory, schemas
  app/mcp_tools/         the MCP server and its 15 tools
  app/genie/             agent graph, saved-chat runner, Genie web routes (chat, history, voice, events)
  app/web/               account pages + OAuth consent, REST Commerce API
  app/templates, static  HTML, CSS, JS, food illustrations
  sql/                   00_reset, 01_auth, 02_commerce, 03_chat
  seed.py                loads the dataset, screens descriptions
  voice_agent.py         LiveKit voice worker
  tests/                 pytest: rules (unit) and commerce/MCP (integration)
evals/run_evals.py       M6 eval runner
render.yaml              Render deployment
```

## Run locally

Python 3.11+, a Supabase project, a Groq API key (LiveKit and SMTP optional).

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt pytest
copy .env.example .env        # then fill it in
```

1. In the Supabase SQL editor run `backend/sql/00_reset.sql`, `01_auth.sql`, `02_commerce.sql`, `03_chat.sql` in order.
2. `cd backend` then `..\.venv\Scripts\python.exe seed.py` (120 restaurants, 3,000 dishes, 8 flagged descriptions).
3. `..\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000` and open http://127.0.0.1:8000.
4. Voice (optional): `..\.venv\Scripts\python.exe voice_agent.py download-files`, then `voice_agent.py dev`.
5. Claude against your laptop: set `PUBLIC_URL` to your ngrok URL, restart, and run `tunnel.py`.
6. Tests: `..\.venv\Scripts\python.exe -m pytest` (34 tests; integration tests use your Supabase and clean up).

Without SMTP settings, email codes are printed in the server terminal.

## Deploy on Render

1. Push this repo to GitHub (public).
2. Render → **New → Blueprint** → pick the repo. It reads `render.yaml` and creates the `twiggy` web service.
3. Fill the secret values (Supabase, Groq, SMTP, LiveKit). After the first deploy, set `PUBLIC_URL` to the service URL
   (`https://twiggy-xxxx.onrender.com`) and redeploy: OAuth discovery documents contain it.
4. Check `https://<service>/health`, then reconnect Claude to `https://<service>/mcp`.

Free Render services sleep when idle (first request takes about 30 s). Voice needs the worker: run
`voice_agent.py start` locally with `MCP_INTERNAL_URL=https://<service>/mcp`, or enable the worker in `render.yaml`.

## Walkthrough notes

- **Why the confirmation id lives in code:** `app/commerce/service.py`, comment above `preview_order`; ARCHITECTURE.md section 5.
- **How Genie decides to ask or act:** `app/genie/agent.py`, comment above `gate`; ARCHITECTURE.md section 7.
- **One eval failure and what changed:** intent 20 (Rs 170 dessert for "under 150") and intent 5 (an invented
  limit); see "Eval failures and what changed" above. Both fixes are marked `EVAL FIX` in the code.
