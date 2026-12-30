"""JSON documents and media files under one data folder."""
import os
import re
import shutil
import uuid
from pathlib import Path

from .models import ID, Project, Voice

DATA = Path(os.environ.get("VOICE_STUDIO_DATA", Path(__file__).parent.parent / "data")).resolve()


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _folder(kind: str, id_: str) -> Path:
    if not re.match(ID, id_):
        raise KeyError(id_)
    return DATA / kind / id_


def voice_dir(id_: str) -> Path:
    return _folder("voices", id_)


def project_dir(id_: str) -> Path:
    return _folder("projects", id_)


def _save(folder: Path, doc) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f"doc.{uuid.uuid4().hex}.tmp"
    tmp.write_text(doc.model_dump_json(indent=1), encoding="utf-8")
    tmp.replace(folder / "doc.json")  # atomic: a crash never leaves half a project


def _load(folder: Path, model):
    path = folder / "doc.json"
    if not path.exists():
        raise KeyError(folder.name)
    return model.model_validate_json(path.read_text(encoding="utf-8"))


def _all(kind: str, model) -> list:
    paths = sorted((DATA / kind).glob("*/doc.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [_load(p.parent, model) for p in paths]


def save_voice(v: Voice): _save(voice_dir(v.id), v)
def load_voice(id_: str) -> Voice: return _load(voice_dir(id_), Voice)
def voices() -> list[Voice]: return _all("voices", Voice)
def save_project(p: Project): _save(project_dir(p.id), p)
def load_project(id_: str) -> Project: return _load(project_dir(id_), Project)
def projects() -> list[Project]: return _all("projects", Project)
def delete(folder: Path): shutil.rmtree(folder)
