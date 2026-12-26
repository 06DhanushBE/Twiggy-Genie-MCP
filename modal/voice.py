"""Genie's real-time voice worker on Modal (LiveKit Agents). Deploy from the repo root:

    modal deploy modal/voice.py

One always-on CPU container runs `python voice_agent.py start`. It keeps an outbound connection to LiveKit Cloud
and waits for voice sessions: when a user taps the mic in Genie, the web app issues a LiveKit room token whose
room config dispatches agent "genie-voice", and LiveKit hands that job to this worker. Speech-to-text (Deepgram)
and text-to-speech (Inworld) run on LiveKit Inference; replies come from the same Genie graph as text chat, which
calls the live /mcp (MCP_INTERNAL_URL defaults to PUBLIC_URL/mcp from the "twiggy-env" secret).

If the worker process ever exits, the container exits too, and Modal starts a fresh one (min_containers=1).
"""
import os
import subprocess
import threading
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parents[1]
secret = modal.Secret.from_name("twiggy-env")

image = (
    modal.Image.debian_slim(python_version="3.11")
    .pip_install_from_requirements(str(ROOT / "backend" / "requirements.txt"))
    .pip_install("livekit-agents==1.9.7", "livekit-plugins-silero==1.9.7")
    .env({"PYTHONPATH": "/root/backend"})
    .add_local_dir(ROOT / "backend", "/root/backend", copy=True, ignore=["tests", "**/__pycache__"])
    # Download the voice models into the image once, so a new container starts quickly.
    .run_commands("cd /root/backend && python voice_agent.py download-files", secrets=[secret])
)

app = modal.App("twiggy-voice", image=image)


@app.cls(secrets=[secret], min_containers=1, max_containers=1, cpu=2.0, memory=4096, timeout=24 * 60 * 60)
class VoiceWorker:
    @modal.enter()
    def start(self):
        self.proc = subprocess.Popen(["python", "voice_agent.py", "start"], cwd="/root/backend")

        def watch():
            code = self.proc.wait()
            print(f"voice worker exited with code {code}; restarting the container")
            os._exit(1)

        threading.Thread(target=watch, daemon=True).start()

    @modal.method()
    def status(self) -> str:
        """Health check: `modal run modal/voice.py` (or call VoiceWorker().status.remote())."""
        return "running" if self.proc.poll() is None else f"exited {self.proc.returncode}"


@app.local_entrypoint()
def main():
    print(VoiceWorker().status.remote())
