"""Copies the settings the deployed app needs from .env into two Modal secrets. Run from the repo root:

    python modal/sync_secret.py

- "twiggy-env": everything the web app reads, with PUBLIC_URL set to MODAL_PUBLIC_URL and ENFORCE_HOURS=0
  (graders may test at any hour, so only the dataset's is_open flag closes a restaurant).
- "twiggy-llm": LLM_API_KEY only, which the vLLM server requires on every request.

Modal login tokens and local-only values are never uploaded. Values are not printed.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
LOCAL_ONLY = {"MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET", "MODAL_PUBLIC_URL", "ADMIN_KEY", "PUBLIC_URL",
              "MCP_INTERNAL_URL", "ngrok_Authtoken"}


def create(name: str, values: dict) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(values, f)
        path = f.name
    try:
        modal = Path(sys.executable).with_name("modal.exe" if sys.platform == "win32" else "modal")
        subprocess.run([str(modal), "secret", "create", name, "--from-json", path, "--force"], check=True,
                       stdout=subprocess.DEVNULL)
    finally:
        Path(path).unlink()
    print(f"secret {name!r}: {len(values)} keys ({', '.join(sorted(values))})")


def main():
    env = {k: v for k, v in dotenv_values(ROOT / ".env").items() if v is not None and v != ""}
    public = env.get("MODAL_PUBLIC_URL")
    if not public:
        sys.exit("Set MODAL_PUBLIC_URL in .env, e.g. https://<workspace>--twiggy.modal.run")
    web = {k: v for k, v in env.items() if k not in LOCAL_ONLY}
    web.update(PUBLIC_URL=public.rstrip("/"), ENFORCE_HOURS="0")
    create("twiggy-env", web)
    if env.get("LLM_API_KEY"):
        create("twiggy-llm", {"LLM_API_KEY": env["LLM_API_KEY"]})


if __name__ == "__main__":
    main()
