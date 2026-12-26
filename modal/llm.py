"""Our own open-weight model on Modal: gpt-oss-20b served by vLLM behind an OpenAI-compatible API.

Deploy from the repo root:
    python modal/sync_secret.py       # also creates "twiggy-llm" with LLM_API_KEY from .env
    modal deploy modal/llm.py         # -> https://<workspace>--twiggy-llm.modal.run/v1

Then set LLM_BASE_URL to that /v1 address (in .env, and re-run sync_secret.py for the web app).

Cost control: the GPU scales to zero after 5 idle minutes and at most one GPU runs. The first request after
idling waits for a cold start (weights are cached in a Volume, so it is the model load, not a download).
The organisers' MCP tests don't use this model at all: their own agent calls our tools.
"""
import os
import subprocess

import modal

MODEL = "openai/gpt-oss-20b"
PORT = 8000
# Keep the GPU running (no cold start) during a demo window:  LLM_WARM=1 modal deploy modal/llm.py
# Back to scale-to-zero afterwards:                          modal deploy modal/llm.py      (an H100 is ~$4/hour)
WARM = int(os.getenv("LLM_WARM", "0"))

image = (
    modal.Image.debian_slim(python_version="3.12")
    .uv_pip_install("vllm>=0.10.2", "huggingface_hub[hf_transfer]")
    .env({"HF_HUB_ENABLE_HF_TRANSFER": "1"})
)
hf_cache = modal.Volume.from_name("twiggy-hf-cache", create_if_missing=True)
vllm_cache = modal.Volume.from_name("twiggy-vllm-cache", create_if_missing=True)

app = modal.App("twiggy-llm", image=image)


@app.function(
    gpu="H100",                      # vLLM's gpt-oss kernels target Hopper (H100) and newer
    secrets=[modal.Secret.from_name("twiggy-llm")],
    volumes={"/root/.cache/huggingface": hf_cache, "/root/.cache/vllm": vllm_cache},
    scaledown_window=5 * 60,         # back to zero GPUs after 5 idle minutes
    min_containers=WARM,
    max_containers=1,
    timeout=24 * 60 * 60,
)
@modal.concurrent(max_inputs=16)
@modal.web_server(port=PORT, startup_timeout=20 * 60, label="twiggy-llm")
def serve():
    subprocess.Popen([
        "vllm", "serve", MODEL,
        "--served-model-name", MODEL,
        "--host", "0.0.0.0", "--port", str(PORT),
        "--api-key", os.environ["LLM_API_KEY"],          # only our backend can call it
        "--enable-auto-tool-choice", "--tool-call-parser", "openai",   # function calling for Genie's tools
        "--max-model-len", "32768",
        "--gpu-memory-utilization", "0.90",
    ])
