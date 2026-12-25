"""Settings read from the repo-root .env."""
import hashlib
import os
from email.utils import parseaddr
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[3] / ".env")  # .env lives at the repo root

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]

# Address users and MCP clients reach the server on. OAuth metadata contains it,
# so set it to the ngrok URL while testing through the tunnel.
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")
COOKIE_SECURE = PUBLIC_URL.startswith("https://")

# Key for hashing 6-digit email codes. Falls back to a value derived from the Supabase secret.
APP_SECRET = (os.getenv("APP_SECRET") or hashlib.sha256(("twiggy:" + SUPABASE_KEY).encode()).hexdigest()).encode()

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").replace(" ", "")  # Gmail shows app passwords with spaces
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
# USD per million tokens (input, output), Groq list prices as of Dec 2026. Used for eval cost reports.
GROQ_PRICES = {"openai/gpt-oss-120b": (0.33, 0.71), "openai/gpt-oss-20b": (0.17, 0.36),
               "qwen/qwen3.8-27b": (0.80, 4.00)}

DEMO_SPEED = float(os.getenv("DEMO_SPEED", "1"))         # order simulator runs this many times faster than real time
ENFORCE_HOURS = os.getenv("ENFORCE_HOURS", "1") != "0"   # 0 = only the is_open flag decides if a restaurant is open
MEMORY_EVERY = int(os.getenv("MEMORY_EVERY", "3"))       # rebuild preference memory every N orders
# Genie calls the MCP server over HTTP like any other client. Defaults to this process on port 8000.
# Real-time voice (LiveKit Cloud). Speech-to-text and text-to-speech run on LiveKit Inference.
LIVEKIT_URL = os.getenv("LIVEKIT_URL", "").strip()
LIVEKIT_API_KEY = os.getenv("LIVEKIT_API_KEY", "").strip()
LIVEKIT_API_SECRET = os.getenv("LIVEKIT_API_SECRET", "").strip()
VOICE_AGENT_NAME = "genie-voice"
VOICE_STT_MODEL = os.getenv("VOICE_STT_MODEL", "deepgram/nova-3")
VOICE_STT_LANGUAGE = os.getenv("VOICE_STT_LANGUAGE", "multi")      # English, Hindi and Hinglish
VOICE_TTS_MODEL = os.getenv("VOICE_TTS_MODEL", "inworld/inworld-tts-2")
VOICE_TTS_VOICE = os.getenv("VOICE_TTS_VOICE", "Ashley")
MCP_INTERNAL_URL = os.getenv("MCP_INTERNAL_URL", f"http://127.0.0.1:{os.getenv('PORT', '8000')}/mcp")

# Gmail rejects mail whose From address isn't the account that logged in (DKIM fails),
# so the address is always SMTP_USER. MAIL_FROM only supplies the display name, e.g. "Twiggy".
MAIL_FROM_NAME = parseaddr(os.getenv("MAIL_FROM", ""))[0] or "Twiggy"
