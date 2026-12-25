"""Twiggy backend on Modal: pages, REST API, /mcp (MCP server + OAuth), Genie and the order simulator.

Deploy from the repo root:
    python modal/sync_secret.py       # copies the needed .env values into the Modal secret "twiggy-env"
    modal deploy modal/web.py         # -> https://<workspace>--twiggy.modal.run

Exactly one container runs, always on:
- always on, so Claude and the organisers' tests never wait for a cold start;
- only one, because chat locks, the login rate limiter and the simulator loop live in process memory.
"""
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parents[1]

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install_from_requirements(str(ROOT / "backend" / "requirements.txt"))
    .env({"PYTHONPATH": "/root/backend"})
    .add_local_dir(ROOT / "backend", "/root/backend",
                   ignore=["tests", "**/__pycache__", "voice_agent.py", "requirements-voice.txt", "pytest.ini"])
)

app = modal.App("twiggy", image=image)


@app.function(
    secrets=[modal.Secret.from_name("twiggy-env")],
    min_containers=1,           # always warm
    max_containers=1,           # in-memory state must not be split across containers
    timeout=24 * 60 * 60,
)
@modal.concurrent(max_inputs=200)  # one container serves many requests at once (SSE streams stay open)
@modal.asgi_app(label="twiggy")
def web():
    # PUBLIC_URL, ENFORCE_HOURS=0 and the LLM settings come from the "twiggy-env" secret (see sync_secret.py).
    from app.main import app as fastapi_app
    return fastapi_app
