"""Saved documents. Every file name is pattern-checked because it reaches ffmpeg."""
from typing import Literal, Optional

from pydantic import BaseModel, Field

ID = r"^[a-f0-9]{12}$"
SIZES = {"9:16": (1080, 1920), "4:5": (1080, 1350), "1:1": (1080, 1080), "16:9": (1920, 1080)}


class Visual(BaseModel):
    id: str = Field(pattern=ID)
    file: str = Field(pattern=r"^v_[a-f0-9]{12}\.(mp4|jpg)$")
    kind: Literal["video", "image"]
    name: str = Field("", max_length=200)
    source_duration: float = Field(0, ge=0)
    trim: float = Field(0, ge=0)
    length: float = Field(gt=0.05, le=3600)
    volume: float = Field(1, ge=0, le=1)
    has_audio: bool = False


class Segment(BaseModel):
    id: str = Field(pattern=ID)
    text: str = Field("", max_length=1000)
    voice_id: Optional[str] = Field(None, pattern=ID)
    start: float = Field(0, ge=0, le=3600)
    placed: bool = False
    speed: float = Field(1, ge=0.5, le=2)
    volume: float = Field(1, ge=0, le=2)
    expression: float = Field(0.5, ge=0, le=1)
    take: int = Field(0, ge=0)
    audio: Optional[str] = Field(None, pattern=r"^t_[a-f0-9]{20}\.wav$")
    duration: float = Field(0, ge=0)
    made_from: str = Field("", max_length=1200)

    @property
    def length(self) -> float:
        return self.duration / self.speed


class Music(BaseModel):
    file: str = Field(pattern=r"^m_[a-f0-9]{12}\.wav$")
    name: str = Field("", max_length=200)
    volume: float = Field(0.35, ge=0, le=1)
    duck: bool = True


class Captions(BaseModel):
    enabled: bool = True
    style: Literal["phrase", "line"] = "phrase"
    size: float = Field(4.5, ge=2, le=9)  # percent of frame height
    position: float = Field(70, ge=8, le=95)  # percent from the top
    color: str = Field("#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    box: bool = False


class Project(BaseModel):
    id: str = Field(pattern=ID)
    name: str = Field("Untitled reel", min_length=1, max_length=100)
    aspect: Literal["9:16", "4:5", "1:1", "16:9"] = "9:16"
    fit: Literal["cover", "contain"] = "cover"
    background: str = Field("#15171c", pattern=r"^#[0-9a-fA-F]{6}$")
    disclosure: bool = True
    visuals: list[Visual] = Field([], max_length=60)
    segments: list[Segment] = Field([], max_length=200)
    music: Optional[Music] = None
    captions: Captions = Captions()

    def total(self) -> float:
        voice = [s.start + s.length for s in self.segments if s.audio]
        return max([sum(v.length for v in self.visuals), *voice, 0])


class Voice(BaseModel):
    id: str = Field(pattern=ID)
    name: str = Field(min_length=1, max_length=60)
    engine: Literal["local", "elevenlabs"]
    language: str = Field(pattern=r"^[a-z]{2}$")
    consent_at: str
    sample_duration: float
    remote_id: Optional[str] = None
