# Twiggy Genie

Food ordering from any AI assistant, built on one FastAPI backend:

- **Twiggy Commerce API**: restaurants, menus, carts, orders and an order-status simulator, seeded from `twiggy_genie_v1/`.
- **Twiggy MCP server** at `/mcp`: Streamable HTTP, OAuth 2.1 per user (Claude, Cursor, MCP Inspector), plus eval tokens.
- **Genie** at `/genie`: Twiggy's own agent (LangGraph + gpt-oss, on Groq or our own vLLM server on Modal) that orders through the same MCP tools, with streamed
  replies, a readable tool-call trace, a live cart, live order tracking, saved chats and real-time voice (LiveKit).

Live demo: `https://bedhanush1--twiggy.us-east.modal.run` · Setup guide for MCP clients: `https://bedhanush1--twiggy.us-east.modal.run/connect` · Design: [ARCHITECTURE.md](ARCHITECTURE.md)

## Get a test token (for automated tests)

```bash
curl -X POST https://bedhanush1--twiggy.us-east.modal.run/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "..."}
```

Each call creates a fresh user with that profile. Send the token as `Authorization: Bearer <token>` to
`https://bedhanush1--twiggy.us-east.modal.run/mcp`; it is valid for 7 days. `diet` is `veg`, `jain`, `eggetarian` or `nonveg`; `city` is one of
Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune.

```bash
npx @modelcontextprotocol/inspector --cli https://bedhanush1--twiggy.us-east.modal.run/mcp --transport http \
  --header "Authorization: Bearer <token>" --method tools/list
```

## Connect a real MCP client

- **Claude (web or desktop):** Customize → Connectors → Add custom connector. URL `https://bedhanush1--twiggy.us-east.modal.run/mcp`, sign-in
  method **OAuth**, OAuth client **Automatic registration (DCR)**. Click Connect: the Twiggy login/signup page opens,
  you set up your food profile and click Allow. Then set the read tools to **Always allow** under Tool permissions.
- **Cursor:** add `{"mcpServers": {"twiggy": {"url": "https://bedhanush1--twiggy.us-east.modal.run/mcp"}}}` to `.cursor/mcp.json`, then Login.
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
| Engineering                     | Modal deployment (`modal/`), tests (`backend/tests`), this README, ARCHITECTURE.md                                                                                                                          |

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

**Final run: intents 1-25, all through Genie end to end against the live `/mcp` on Modal, on our own model
(gpt-oss-20b on vLLM, one H100).** Full table: [evals/RESULTS.md](evals/RESULTS.md); transcripts: `evals/results.json`.

| Metric | Value |
|---|---|
| Task success | 25/25 (100%) |
| Constraint violations | 0 |
| Average tool calls per intent | 5.2 |
| Latency per intent, all turns | mean 43 s, p50 37 s, max 187 s (the first intent includes the GPU cold start) |
| LLM calls / tokens | 179 calls, 470,319 in, 11,334 out |
| Cost | $1.19 total, $0.048 per intent (GPU time at $3.95/h for an H100; tokens are not billed) |

Earlier run on Groq's free tier (`evals/RESULTS_groq.md`): 23/24 (96%), 1 violation, mean latency 138 s, spread
over three models because each allows only 200K tokens a day. It ran before and during the two fixes below; moving
to our own model removed the quota and the rate-limit waits, which is why latency fell from 138 s to 43 s.

Honest notes: "refuse or alternative" passes whenever no unsafe dish was ever added, which the server already
guarantees, so it measures the guardrail more than the wording. 25 intents is a small sample; several are repeats
of the same request in different cities.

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
   *After:* PASS in the final run: Mumbai has no safe dessert under Rs 150, and Genie said so instead of ordering.

Reproduce (any server: local or the Modal URL; `--resume` continues an interrupted run):

```bash
# our own model on Modal (set LLM_BASE_URL, LLM_API_KEY, LLM_MODEL), or leave LLM_BASE_URL empty for Groq
.venv/Scripts/python evals/run_evals.py --limit 25 --base-url https://bedhanush1--twiggy.us-east.modal.run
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
modal/                   Modal deployment: web.py (app), voice.py (voice worker), llm.py (vLLM model), sync_secret.py
```

## Run locally

Python 3.11+, a Supabase project, a Groq API key or our Modal model (LiveKit and SMTP optional).

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt pytest
copy .env.example .env        # then fill it in
```

1. In the Supabase SQL editor run `backend/sql/00_reset.sql`, `01_auth.sql`, `02_commerce.sql`, `03_chat.sql` in order.
2. `cd backend` then `..\.venv\Scripts\python.exe seed.py` (120 restaurants, 3,000 dishes, 8 flagged descriptions).
3. `..\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000` and open http://127.0.0.1:8000.
4. Voice (optional): `..\.venv\Scripts\python.exe -m pip install -r requirements-voice.txt`, then
   `voice_agent.py download-files` once and `voice_agent.py dev`.
5. Claude needs a public HTTPS address, so test it against the Modal deployment below.
6. Tests: `..\.venv\Scripts\python.exe -m pytest` (34 tests; integration tests use your Supabase and clean up).

Without SMTP settings, email codes are printed in the server terminal.

## Deploy on Modal

Live: `https://bedhanush1--twiggy.us-east.modal.run` (web app, one always-on CPU container) and our own model at
`https://bedhanush1--twiggy-llm.us-east.modal.run/v1` (gpt-oss-20b on vLLM, one H100, scales to zero when idle).

```powershell
.venv\Scripts\python.exe -m pip install modal
.venv\Scripts\modal.exe token new                  # once: saves your Modal login
# .env: MODAL_PUBLIC_URL=https://<workspace>--twiggy.<region>.modal.run, LLM_API_KEY=<any long random text>
.venv\Scripts\python.exe modal\sync_secret.py     # copies the needed .env values into Modal secrets
.venv\Scripts\modal.exe deploy modal\web.py       # Twiggy, /mcp, Genie
.venv\Scripts\modal.exe deploy modal\voice.py     # real-time voice worker (always on)
.venv\Scripts\modal.exe deploy modal\llm.py       # optional: our own model
```

To run Genie on our model instead of Groq, set `LLM_BASE_URL=https://<workspace>--twiggy-llm.<region>.modal.run/v1`
in `.env`, run `sync_secret.py` again, then `modal app stop twiggy` and `modal deploy modal/web.py` (a fresh
container picks up the new secret). Empty `LLM_BASE_URL` means Groq.

- **Why one always-on container:** Claude and the graders' tests connect to `/mcp` directly and must not wait for
  a cold start; chat locks, the login rate limiter and the order simulator live in process memory.
- **Modal ends web requests after 150 s:** the order-event stream reconnects every 2 minutes and resumes from the
  last event id; if a Genie reply outlasts its stream, the page waits for the saved reply and redraws the chat.
- **The model's cost:** billed per GPU second. The graders' MCP tests don't use it (their own agent calls our
  tools), so it only runs for Genie chats and our evals, and scales to zero after 5 idle minutes.
- **Voice:** `modal deploy modal/voice.py` runs the LiveKit voice worker in its own always-on container.
  Tap the mic in Genie: LiveKit dispatches the session to that worker, which uses the same Genie graph and `/mcp`.

## Walkthrough notes

- **Why the confirmation id lives in code:** `app/commerce/service.py`, comment above `preview_order`; ARCHITECTURE.md section 5.
- **How Genie decides to ask or act:** `app/genie/agent.py`, comment above `gate`; ARCHITECTURE.md section 7.
- **One eval failure and what changed:** intent 20 (Rs 170 dessert for "under 150") and intent 5 (an invented
  limit); see "Eval failures and what changed" above. Both fixes are marked `EVAL FIX` in the code.
