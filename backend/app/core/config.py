"""Settings read from the repo-root .env (locally) or the Modal secret `twiggy-env` (deployed)."""
import hashlib
import os
from email.utils import parseaddr
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[3] / ".env")  # .env lives at the repo root; absent on Modal

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]

# Address users and MCP clients reach the server on. OAuth discovery documents contain it, so it must be the
# real public address: http://127.0.0.1:8000 locally, https://<workspace>--twiggy.modal.run when deployed.
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")
COOKIE_SECURE = PUBLIC_URL.startswith("https://")

# Key for hashing 6-digit email codes. Falls back to a value derived from the Supabase secret.
APP_SECRET = (os.getenv("APP_SECRET") or hashlib.sha256(("twiggy:" + SUPABASE_KEY).encode()).hexdigest()).encode()

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").replace(" ", "")  # Gmail shows app passwords with spaces
# Gmail rejects mail whose From address isn't the account that logged in (DKIM fails),
# so the address is always SMTP_USER. MAIL_FROM only supplies the display name, e.g. "Twiggy".
MAIL_FROM_NAME = parseaddr(os.getenv("MAIL_FROM", ""))[0] or os.getenv("MAIL_FROM", "") or "Twiggy"

# ---------- LLM (Genie, voice, seed screening) ----------
# Any OpenAI-compatible endpoint. Empty LLM_BASE_URL = Groq. Set it to the Modal vLLM server
# (https://<workspace>--twiggy-llm.modal.run/v1) to use our own open-weight model instead.
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
if LLM_BASE_URL:
    LLM_PROVIDER = "modal"
    LLM_API_KEY = os.getenv("LLM_API_KEY", "")
    LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-20b")
else:
    LLM_PROVIDER = "groq"
    LLM_BASE_URL = "https://api.groq.com/openai/v1"
    LLM_API_KEY = GROQ_API_KEY
    LLM_MODEL = GROQ_MODEL
# When Groq is the main provider: our Modal model takes over a turn that hits Groq's rate limit.
FALLBACK_LLM_BASE_URL = os.getenv("FALLBACK_LLM_BASE_URL", "").strip().rstrip("/") if LLM_PROVIDER == "groq" else ""
# USD per million tokens (input, output), Groq list prices as of Dec 2026. Used for eval cost reports.
GROQ_PRICES = {"openai/gpt-oss-120b": (0.33, 0.71), "openai/gpt-oss-20b": (0.17, 0.36),
               "qwen/qwen3.8-27b": (0.80, 4.00)}
# Our own model is billed per GPU second, not per token: USD per hour of the GPU in modal/llm.py.
GPU_PRICE_PER_HOUR = float(os.getenv("GPU_PRICE_PER_HOUR", "3.95"))

# ---------- simulator, memory ----------
DEMO_SPEED = float(os.getenv("DEMO_SPEED", "1"))         # order simulator runs this many times faster than real time
ENFORCE_HOURS = os.getenv("ENFORCE_HOURS", "1") != "0"   # 0 = only the is_open flag decides if a restaurant is open
MEMORY_EVERY = int(os.getenv("MEMORY_EVERY", "3"))       # rebuild preference memory every N orders

# Genie calls the MCP server over HTTP like any other client (Claude, Cursor). On Modal there is no local port,
# so this defaults to the public address.
MCP_INTERNAL_URL = os.getenv("MCP_INTERNAL_URL", f"{PUBLIC_URL}/mcp")

# ---------- real-time voice (LiveKit Cloud; speech-to-text and text-to-speech on LiveKit Inference) ----------
LIVEKIT_URL = os.getenv("LIVEKIT_URL", "").strip()
LIVEKIT_API_KEY = os.getenv("LIVEKIT_API_KEY", "").strip()
LIVEKIT_API_SECRET = os.getenv("LIVEKIT_API_SECRET", "").strip()
VOICE_AGENT_NAME = "genie-voice"
VOICE_STT_MODEL = os.getenv("VOICE_STT_MODEL", "deepgram/nova-3")
VOICE_STT_LANGUAGE = os.getenv("VOICE_STT_LANGUAGE", "multi")      # English, Hindi and Hinglish
VOICE_TTS_MODEL = os.getenv("VOICE_TTS_MODEL", "inworld/inworld-tts-2")
VOICE_TTS_VOICE = os.getenv("VOICE_TTS_VOICE", "Ashley")
