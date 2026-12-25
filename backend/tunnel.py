"""Expose the local backend (port 8000) over HTTPS with ngrok. Run from the backend folder: python tunnel.py"""
import os
import time
from pathlib import Path

import ngrok
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

listener = ngrok.forward(8000, authtoken=os.environ["ngrok_Authtoken"])
url = listener.url()
print(f"Public URL : {url}")
print(f"MCP URL    : {url}/mcp   <- paste this into Claude")
if os.getenv("PUBLIC_URL", "").rstrip("/") != url:
    print(f"\nWARNING: set PUBLIC_URL={url} in .env and restart uvicorn, or OAuth sign-in will fail.")
print("\nPress Ctrl+C to stop the tunnel.")
try:
    while True:
        time.sleep(3600)
except KeyboardInterrupt:
    ngrok.disconnect(url)
