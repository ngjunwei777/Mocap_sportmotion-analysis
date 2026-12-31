"""Voice Studio web server. Run: python -m app.main"""
import hashlib
import re
import shutil
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, engines, media, store
from .models import ID, Project, Voice

MIN_SAMPLE = 6  # seconds; Chatterbox conditions on the first 6 to 10 s

app = FastAPI(title="Voice Studio")
STATIC = Path(__file__).parent.parent / "static"


@app.middleware("http")
async def guard(request: Request, call_next):
    if not auth.PASSWORD and request.url.hostname not in auth.LOCAL_HOSTS:
        return JSONResponse({"detail": "Set VOICE_STUDIO_PASSWORD to use this from another device."}, 400)
    # Stop other websites from driving the app through the user's browser.
    site, origin = request.headers.get("sec-fetch-site"), request.headers.get("origin")
    foreign = (site not in ("same-origin", "none") if site else
               bool(origin) and urlparse(origin).netloc != request.headers.get("host"))
    if request.method not in ("GET", "HEAD") and foreign:
        return JSONResponse({"detail": "Cross-site request refused."}, 403)
    if auth.PASSWORD and request.url.path != "/login" and not auth.valid_session(request.cookies.get(auth.COOKIE, "")):
        if request.url.path.startswith("/api"):
            return JSONResponse({"detail": "Please sign in again."}, 401)
        return RedirectResponse("/login", 303)
    return await call_next(request)


def login_page(problem: str = "", code: int = 200):
    page = (STATIC / "login.html").read_text(encoding="utf-8").replace("<!--problem-->", problem)
    return HTMLResponse(page, code, headers={"Cache-Control": "no-store"})


@app.get("/login")
def show_login():
    return login_page()


@app.post("/login")
def login(request: Request, password: str = Form("")):
    if not auth.PASSWORD:
        return RedirectResponse("/", 303)
    if auth.locked():
        return login_page("Too many wrong passwords. Wait a minute, then try again.", 429)
    if not auth.check_password(password):
        return login_page("That password is not right.", 401)
    r = RedirectResponse("/", 303)
    r.set_cookie(auth.COOKIE, auth.new_session(), max_age=auth.MAX_AGE, httponly=True, samesite="strict",
                 secure=request.url.hostname not in auth.LOCAL_HOSTS)
    return r


@app.exception_handler(KeyError)
def missing(_, exc):
    return JSONResponse({"detail": "Not found."}, 404)


@app.exception_handler(media.MediaError)
def bad_media(_, exc):
    return JSONResponse({"detail": str(exc)}, 422)


# --- Background jobs --------------------------------------------------------

jobs: dict[str, dict] = {}
speech_pool = ThreadPoolExecutor(1)
media_pool = ThreadPoolExecutor(2)


def start_job(pool, work) -> dict:
    job = {"id": store.new_id(), "state": "waiting", "progress": 0, "message": "Waiting", "result": None}
    jobs[job["id"]] = job

    def progress(value, message=None):
        job["progress"] = value
        if message:
            job["message"] = message

    def run():
        job["state"] = "running"
        try:
            job["result"] = work(progress)
            job.update(state="done", progress=1)
        except (engines.EngineError, media.MediaError) as e:
            job.update(state="failed", message=str(e))
        except Exception as e:
            traceback.print_exc()
            job.update(state="failed", message=f"Unexpected error: {e}")

    pool.submit(run)
    return job


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    return jobs[job_id]


@app.get("/api/status")
def status():
    found = {}
    for key, engine in engines.ENGINES.items():
        ok, note = engine.available()
        found[key] = {"available": ok, "note": note}
    return {"engines": found, "languages": engines.LANGUAGES, "min_sample": MIN_SAMPLE}


# --- Voices -----------------------------------------------------------------

def _spool(upload: UploadFile, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"upload_{store.new_id()}"
    with path.open("wb") as f:
        shutil.copyfileobj(upload.file, f)
    return path


@app.get("/api/voices")
def list_voices():
    return store.voices()


@app.post("/api/voices")
def add_voice(name: str = Form(min_length=1, max_length=60), engine: Literal["local", "elevenlabs"] = Form(),
              language: str = Form("en"), consent: bool = Form(False), sample: UploadFile = File()):
    if not consent:
        raise HTTPException(422, "Confirm that this is your voice or that you have the speaker's permission.")
    if language not in engines.LANGUAGES:
        raise HTTPException(422, "Unknown language.")
    id_ = store.new_id()
    folder = store.voice_dir(id_)
    raw = _spool(sample, folder)
    try:
        seconds = media.import_sample(raw, folder / "sample.wav")
        if seconds < MIN_SAMPLE:
            raise media.MediaError(f"The sample has {seconds:.1f} s of sound. "
                                   f"Use at least {MIN_SAMPLE} s; 10 to 30 s works better.")
        voice = Voice(id=id_, name=name, engine=engine, language=language, sample_duration=seconds,
                      consent_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        store.save_voice(voice)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    raw.unlink()
    return voice


@app.get("/api/voices/{voice_id}/sample")
def voice_sample(voice_id: str):
    store.load_voice(voice_id)
    return FileResponse(store.voice_dir(voice_id) / "sample.wav")


@app.delete("/api/voices/{voice_id}")
def delete_voice(voice_id: str):
    voice = store.load_voice(voice_id)
    try:
        engines.ENGINES[voice.engine].forget(voice)
    except (engines.EngineError, KeyError) as e:
        raise HTTPException(502, f"The copy at ElevenLabs could not be deleted, so nothing was removed. {e}")
    store.delete(store.voice_dir(voice_id))
    return {"ok": True}


# --- Projects ---------------------------------------------------------------

@app.get("/api/projects")
def list_projects():
    return [{"id": p.id, "name": p.name} for p in store.projects()]


class NewProject(BaseModel):
    name: str = Field("Untitled reel", min_length=1, max_length=100)


@app.post("/api/projects")
def add_project(body: NewProject):
    p = Project(id=store.new_id(), name=body.name)
    store.save_project(p)
    return p


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    return store.load_project(project_id)


@app.put("/api/projects/{project_id}")
def put_project(project_id: str, body: Project):
    store.load_project(project_id)
    if body.id != project_id:
        raise HTTPException(422, "Project id mismatch.")
    store.save_project(body)
    return {"ok": True}


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    store.load_project(project_id)
    store.delete(store.project_dir(project_id))
    return {"ok": True}


@app.post("/api/projects/{project_id}/media")
def add_media(project_id: str, kind: Literal["visual", "music"] = Form(), file: UploadFile = File()):
    store.load_project(project_id)
    folder = store.project_dir(project_id)
    raw = _spool(file, folder)
    name = (file.filename or "")[:200]

    def work(progress):
        progress(0, "Preparing " + name)
        id_ = store.new_id()
        try:
            if kind == "music":
                media.import_music(raw, folder / f"m_{id_}.wav", progress)
                return {"file": f"m_{id_}.wav", "name": name}
            return {"id": id_, "name": name, **media.import_visual(raw, folder, f"v_{id_}", progress)}
        finally:
            raw.unlink(missing_ok=True)

    return start_job(media_pool, work)


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    voice_id: str = Field(pattern=ID)
    expression: float = Field(0.5, ge=0, le=1)
    take: int = Field(0, ge=0)


@app.post("/api/projects/{project_id}/speak")
def speak(project_id: str, body: SpeakRequest):
    store.load_project(project_id)
    voice = store.load_voice(body.voice_id)
    engine = engines.ENGINES[voice.engine]
    ok, note = engine.available()
    if not ok:
        raise HTTPException(409, note)
    folder = store.project_dir(project_id)
    # Same words, voice and take always give the same file, so nothing is paid for or computed twice.
    digest = hashlib.sha256(repr((voice.id, body.text, round(body.expression, 3), body.take)).encode()).hexdigest()
    out = folder / f"t_{digest[:20]}.wav"

    def work(progress):
        if not out.exists():
            raw, clean = out.with_suffix(".raw.wav"), out.with_suffix(".tmp.wav")
            try:
                engine.speak(store.load_voice(voice.id), body.text, body.expression, int(digest[:7], 16), raw, progress)
                media.import_take(raw, clean)
                clean.replace(out)
            finally:
                raw.unlink(missing_ok=True)
                clean.unlink(missing_ok=True)
        return {"audio": out.name, "duration": media.probe(out)["duration"]}

    return start_job(speech_pool, work)


@app.post("/api/projects/{project_id}/export")
def export(project_id: str):
    p = store.load_project(project_id)
    folder = store.project_dir(project_id)
    exports = folder / "exports"
    exports.mkdir(exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", p.name).strip("-").lower()[:40] or "reel"
    out = exports / f"{slug}-{datetime.now():%Y%m%d-%H%M%S}-{store.new_id()[:4]}.mp4"

    def work(progress):
        progress(0, "Rendering")
        try:
            media.render(p, folder, out, progress)
        except BaseException:
            for ext in (".mp4", ".wav", ".srt"):
                out.with_suffix(ext).unlink(missing_ok=True)
            raise
        return {"video": out.name, "voice": out.with_suffix(".wav").name, "captions": out.with_suffix(".srt").name}

    return start_job(media_pool, work)


@app.get("/api/projects/{project_id}/files/{name}")
def project_file(project_id: str, name: str, speed: float = Query(1, ge=0.5, le=2)):
    folder = store.project_dir(project_id)
    if not re.fullmatch(r"[vmt]_[a-f0-9]+\.(mp4|jpg|wav|m4a)", name) or not (folder / name).is_file():
        raise KeyError(name)
    if speed != 1 and name.startswith("t_"):
        return FileResponse(media.at_speed(folder / name, speed))
    return FileResponse(folder / name)


@app.get("/api/projects/{project_id}/exports/{name}")
def export_file(project_id: str, name: str, download: bool = False):
    path = store.project_dir(project_id) / "exports" / name
    if not re.fullmatch(r"[a-z0-9-]+\.(mp4|wav|srt)", name) or not path.is_file():
        raise KeyError(name)
    return FileResponse(path, filename=name if download else None)


app.mount("/", StaticFiles(directory=STATIC, html=True))


def run():
    import uvicorn

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise SystemExit(f"{tool} was not found. Install ffmpeg first (see README.md).")
    filters = media.subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
    if not re.search(r"\bass\b", filters):
        raise SystemExit("This ffmpeg was built without libass, which draws the captions. Install a full build.")
    print("Voice Studio: http://127.0.0.1:8000")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    run()
