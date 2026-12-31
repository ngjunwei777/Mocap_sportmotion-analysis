"""Everything that touches ffmpeg: importing media, captions and the final render."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError

from .models import SIZES, Project

pillow_heif.register_heif_opener()  # iPhone photos

FPS = 30
AUDIO = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"


class MediaError(RuntimeError):
    """A problem worth showing to the user as is."""


def ffmpeg(args: list, total: float = 0, progress=None, cwd: Path = None) -> None:
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
           "-progress", "pipe:1", "-nostats", *map(str, args)]
    with tempfile.TemporaryFile("w+", errors="replace") as err:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, cwd=cwd) as p:
            for line in p.stdout:
                m = re.match(r"out_time_us=(\d+)", line)
                if m and progress and total:
                    progress(min(int(m[1]) / 1e6 / total, 0.99))
        if p.returncode:
            err.seek(0)
            raise MediaError("ffmpeg could not process this: " + err.read()[-600:].strip())


def probe(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
                       capture_output=True, text=True)
    try:
        info = json.loads(r.stdout or "{}")
        streams = info["streams"]
        duration = float(info["format"].get("duration", 0))
    except (KeyError, ValueError):
        raise MediaError("This file is not a video, picture or sound that ffmpeg can read.")
    return {
        "hdr": any(s.get("color_transfer") in ("arib-std-b67", "smpte2084") for s in streams),
        "duration": duration,
        "audio": any(s["codec_type"] == "audio" for s in streams),
        "video": any(s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
                     for s in streams),
    }


def _need_audio(src: Path):
    if not probe(src)["audio"]:
        raise MediaError("There is no sound in this file.")


def import_sample(src: Path, out: Path) -> float:
    """Clean mono sample, leading silence removed, at most 30 s."""
    _need_audio(src)
    ffmpeg(["-i", src, "-vn", "-af",
            "highpass=f=60,silenceremove=start_periods=1:start_threshold=-45dB",
            "-t", 30, "-ac", 1, "-ar", 24000, "-c:a", "pcm_s16le", out])
    return probe(out)["duration"]


def import_take(src: Path, out: Path) -> float:
    """Even out loudness so lines and voices sit at the same level."""
    ffmpeg(["-i", src, "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ac", 1, "-ar", 48000, "-c:a", "pcm_s16le", out])
    return probe(out)["duration"]


def at_speed(take: Path, speed: float) -> Path:
    """The take as it will sound in the export, for the preview. Kept for next time."""
    out = take.with_name(f"{take.stem}.x{round(speed * 100)}.wav")
    if not out.exists():
        with tempfile.TemporaryDirectory(dir=take.parent) as tmp:
            part = Path(tmp) / "part.wav"
            ffmpeg(["-i", take, "-af", f"atempo={speed}", "-c:a", "pcm_s16le", part])
            part.replace(out)
    return out


def _preview_sound(src: Path) -> None:
    """A small sound file beside the original, so phones do not download the full one to preview."""
    ffmpeg(["-i", src, "-vn", "-c:a", "aac", "-b:a", "96k", src.with_suffix(".m4a")])


def import_music(src: Path, out: Path, progress) -> float:
    _need_audio(src)
    ffmpeg(["-i", src, "-vn", "-ac", 2, "-ar", 48000, "-c:a", "pcm_s16le", out], probe(src)["duration"], progress)
    _preview_sound(out)
    return probe(out)["duration"]


def import_visual(src: Path, folder: Path, stem: str, progress) -> dict:
    """Pictures become JPEG. Videos become 30 fps H.264, which browsers can preview."""
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((3840, 3840))
            if im.mode in ("RGBA", "LA", "P"):
                im = im.convert("RGBA")
                flat = Image.new("RGBA", im.size, "black")
                im = Image.alpha_composite(flat, im)
            im.convert("RGB").save(folder / f"{stem}.jpg", quality=92)
        return {"file": f"{stem}.jpg", "kind": "image", "source_duration": 0, "length": 4, "has_audio": False}
    except UnidentifiedImageError:
        pass
    info = probe(src)
    if not info["video"]:
        raise MediaError("There is no picture in this file.")
    out = folder / f"{stem}.mp4"
    # HDR phone footage looks grey unless it is converted to standard colours.
    sdr = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv," if info["hdr"] else "")
    for colours in ([sdr, ""] if sdr else [""]):
        try:
            ffmpeg(["-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-vf",
                    f"scale=w='min(1920,iw)':h='min(1920,ih)':force_original_aspect_ratio=decrease:"
                    f"force_divisible_by=2,fps={FPS},{colours}format=yuv420p",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", 18, "-g", FPS,
                    "-c:a", "aac", "-b:a", "192k", "-ar", 48000, "-ac", 2, "-movflags", "+faststart", out],
                   info["duration"], progress)
            break
        except MediaError:
            if not colours:
                raise  # otherwise try once more without converting: some files carry wrong HDR labels
    done = probe(out)
    if done["audio"]:
        _preview_sound(out)
    return {"file": out.name, "kind": "video", "source_duration": done["duration"],
            "length": max(done["duration"], 0.1), "has_audio": done["audio"]}


# --- Captions ---------------------------------------------------------------

_CJK = "\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"


def chunks(text: str, style: str) -> list[tuple[str, float, float]]:
    """Split a line into (text, start, end) with times from 0 to 1.

    Times are estimated from text length; engines do not report word timings.
    static/app.js captionChunks() must stay identical so the preview matches.
    """
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    if style == "line":
        return [(text, 0.0, 1.0)]
    groups, current = [], ""
    for word in re.findall(rf"[{_CJK}]|[^\s{_CJK}]+\s*|\s+", text):
        if current and (len(current) + len(word.strip()) > 22 or re.search(r"[.!?,;:。!?,]\s*$", current)):
            groups.append(current)
            current = ""
        current += word
    groups.append(current)
    size = sum(map(len, groups))
    out, at = [], 0
    for g in groups:
        out.append((g.strip(), at / size, (at + len(g)) / size))
        at += len(g)
    return [c for c in out if c[0]]


def cues(p: Project) -> list[tuple[float, float, str]]:
    out = [(s.start + a * s.length, s.start + b * s.length, t)
           for s in p.segments if s.audio for t, a, b in chunks(s.text, p.captions.style)]
    return sorted(out)


def _clock(t: float, sep: str, digits: int) -> str:
    units = round(t * 10 ** digits)
    s, frac = divmod(units, 10 ** digits)
    return f"{s // 3600:0{2 if digits == 3 else 1}d}:{s // 60 % 60:02d}:{s % 60:02d}{sep}{frac:0{digits}d}"


def srt(p: Project) -> str:
    return "\n".join(f"{i}\n{_clock(a, ',', 3)} --> {_clock(b, ',', 3)}\n{t}\n"
                     for i, (a, b, t) in enumerate(cues(p), 1))


def ass(p: Project) -> str:
    w, h = SIZES[p.aspect]
    c = p.captions
    colour = f"&H00{c.color[5:7]}{c.color[3:5]}{c.color[1:3]}"
    # libass measures the full line height, CSS the em box; 1.12 lines them up for Arial.
    size = round(h * c.size / 100 * 1.12)
    border = f"3,{size // 5},0" if c.box else f"1,{max(size // 14, 2)},0"
    edge = "&H40000000" if c.box else "&H00101010"
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Cap,Arial,{size},{colour},{colour},{edge},{edge},-1,0,0,0,100,100,0,0,{border},5,{w // 12},{w // 12},0,1
Style: Tag,Arial,{round(h * .017)},&H20FFFFFF,&H20FFFFFF,&H60000000,&H60000000,0,0,0,0,100,100,0,0,1,2,0,7,{w // 24},0,{h // 40},1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    rows = []
    if p.disclosure:
        rows.append(f"Dialogue: 0,0:00:00.00,{_clock(p.total(), '.', 2)},Tag,,0,0,0,,AI-generated voice")
    if c.enabled:
        for a, b, t in cues(p):
            # Braces and backslashes are ASS commands, so swap them for look-alikes.
            t = t.replace("\\", "⧵").replace("{", "(").replace("}", ")")
            rows.append(f"Dialogue: 1,{_clock(a, '.', 2)},{_clock(b, '.', 2)},Cap,,0,0,0,,"
                        f"{{\\an5\\pos({w // 2},{round(h * c.position / 100)})}}{t}")
    return head + "\n".join(rows) + "\n"


# --- Render -----------------------------------------------------------------

def render(p: Project, folder: Path, out: Path, progress) -> None:
    """Write out.mp4, out.wav (voices only) and out.srt."""
    total = p.total()
    if total <= 0:
        raise MediaError("Nothing to export yet. Generate a line or add a clip first.")
    w, h = SIZES[p.aspect]
    bg = "0x" + p.background[1:]
    inputs, graph, picture, sound = [], [], "", []
    n = 0

    def add(*args) -> int:
        nonlocal n
        inputs.extend(args)
        n += 1
        return n - 1

    at = 0.0
    for v in p.visuals:
        if v.kind == "image":
            i = add("-loop", 1, "-framerate", FPS, "-t", v.length, "-i", folder / v.file)
        else:
            i = add("-ss", v.trim, "-t", v.length, "-i", folder / v.file)
        fit = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}" if p.fit == "cover" else
               f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={bg}")
        # tpad + trim makes each clip last exactly as long as the timeline says.
        graph.append(f"[{i}:v]{fit},setsar=1,fps={FPS},format=yuv420p,setpts=PTS-STARTPTS,"
                     f"tpad=stop_mode=clone:stop_duration=1,trim=duration={v.length:.4f}[p{i}]")
        picture += f"[p{i}]"
        if v.kind == "video" and v.has_audio and v.volume > 0:
            graph.append(f"[{i}:a]{AUDIO},volume={v.volume},adelay={round(at * 1000)}:all=1[o{i}]")
            sound.append(f"[o{i}]")
        at += v.length
    count = len(p.visuals)
    if total - at > 0.001 or not count:
        graph.append(f"color=c={bg}:s={w}x{h}:r={FPS}:d={total - at:.4f},setsar=1,format=yuv420p[rest]")
        picture += "[rest]"
        count += 1

    spoken = [s for s in p.segments if s.audio]
    voices = ""
    for s in spoken:
        i = add("-i", folder / s.audio)
        graph.append(f"[{i}:a]atempo={s.speed},volume={s.volume},{AUDIO},adelay={round(s.start * 1000)}:all=1[s{i}]")
        voices += f"[s{i}]"
    # A silent bed keeps the voice track full length even with no lines.
    graph.append(f"anullsrc=r=48000:cl=stereo,{AUDIO},atrim=duration={total:.4f}[bed]")
    graph.append(f"[bed]{voices}amix=inputs={len(spoken) + 1}:normalize=0:duration=first,asplit=3[v1][v2][v3]")
    sound.append("[v1]")
    if p.music:
        i = add("-stream_loop", -1, "-i", folder / p.music.file)
        fade = min(1.5, total / 4)
        graph.append(f"[{i}:a]{AUDIO},atrim=duration={total:.4f},volume={p.music.volume},"
                     f"afade=t=out:st={total - fade:.4f}:d={fade:.4f}[mus]")
        if p.music.duck:
            graph.append("[mus][v2]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[duck]")
            sound.append("[duck]")
        else:
            graph.append("[v2]anullsink")
            sound.append("[mus]")
    else:
        graph.append("[v2]anullsink")
    graph.append(f"{''.join(sound)}amix=inputs={len(sound)}:normalize=0:duration=longest,"
                 f"atrim=duration={total:.4f},alimiter=limit=0.89:level=0[mix]")

    subs = out.with_suffix(".ass")
    subs.write_text(ass(p), encoding="utf-8")
    # Run inside the export folder: a bare file name needs no filter escaping on any OS.
    graph.append(f"{picture}concat=n={count}:v=1:a=0,ass={subs.name}[pic]")
    note = ["-metadata", "comment=Contains AI-generated voice"] if spoken else []
    try:
        ffmpeg([*inputs, "-filter_complex", ";".join(graph),
                "-map", "[pic]", "-map", "[mix]", "-t", f"{total:.4f}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", 19, "-pix_fmt", "yuv420p", "-r", FPS,
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", *note, out,
                "-map", "[v3]", "-c:a", "pcm_s16le", out.with_suffix(".wav")],
               total, progress, cwd=out.parent)
    finally:
        subs.unlink(missing_ok=True)
    out.with_suffix(".srt").write_text(srt(p), encoding="utf-8")
