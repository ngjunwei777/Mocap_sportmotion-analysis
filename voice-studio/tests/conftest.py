import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from app import engines, main, store


class ToneEngine:
    """Stands in for a cloning model: a 440 Hz tone, one second per ten characters."""

    calls = 0

    def available(self):
        return True, "test"

    def speak(self, voice, text, expression, seed, out, progress):
        ToneEngine.calls += 1
        make(out, "-f", "lavfi", "-i", f"sine=440:r=24000:d={len(text) / 10}")

    def forget(self, voice):
        pass


def make(path, *args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args), str(path)], check=True)
    return path


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path / "data")
    monkeypatch.setitem(engines.ENGINES, "local", ToneEngine())
    ToneEngine.calls = 0
    return TestClient(main.app, base_url="http://127.0.0.1")


@pytest.fixture
def wait(client):
    def _wait(response):
        assert response.status_code == 200, response.text
        job = response.json()
        for _ in range(600):
            if job["state"] in ("done", "failed"):
                return job
            time.sleep(0.05)
            job = client.get("/api/jobs/" + job["id"]).json()
        raise AssertionError("job never finished")
    return _wait
