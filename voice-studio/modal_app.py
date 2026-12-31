"""Hosts Voice Studio as a private website on Modal. Deploy: modal deploy modal_app.py"""
import os
from pathlib import Path

import modal

PASSWORD = os.environ.get("VOICE_STUDIO_PASSWORD", "")
if modal.is_local() and len(PASSWORD) < 12:
    raise SystemExit("VOICE_STUDIO_PASSWORD must have at least 12 characters.")

HERE = Path(__file__).parent
image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "fonts-liberation", "fonts-noto-cjk")
    .add_local_file(HERE / "requirements.txt", "/req/requirements.txt", copy=True)
    .add_local_file(HERE / "requirements-local.txt", "/req/requirements-local.txt", copy=True)
    .run_commands("pip install -r /req/requirements-local.txt")
    # Voices, projects and the downloaded models all live on the volume.
    .env({"VOICE_STUDIO_DATA": "/data/studio", "HF_HOME": "/data/models"})
    .add_local_dir(HERE / "app", "/root/app", ignore=["**/__pycache__/**"])
    .add_local_dir(HERE / "static", "/root/static")
)
app = modal.App("voice-studio")


@app.function(
    image=image,
    gpu="T4",
    cpu=2,
    memory=8192,
    volumes={"/data": modal.Volume.from_name("voice-studio-data", create_if_missing=True)},
    secrets=[modal.Secret.from_dict({"VOICE_STUDIO_PASSWORD": PASSWORD})],
    max_containers=1,  # jobs live in memory, and this also caps the cost
    scaledown_window=300,  # billing stops five idle minutes after the last request
    timeout=3600,
)
@modal.concurrent(max_inputs=50)
@modal.asgi_app()
def web():
    from app.main import app as site

    return site
