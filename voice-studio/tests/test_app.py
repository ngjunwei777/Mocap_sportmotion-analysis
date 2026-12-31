import json
import re
import shutil
import subprocess

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from conftest import ToneEngine, make

from app import auth, engines, media, store
from app.models import Project, Segment, Voice


def add_voice(client, path, **over):
    data = {"name": "Me", "engine": "local", "language": "en", "consent": "true", **over}
    return client.post("/api/voices", data=data, files={"sample": path.read_bytes()})


def speech(tmp_path, seconds=8):
    return make(tmp_path / "in.wav", "-f", "lavfi", "-i", f"sine=200:d={seconds}")


def level(path, start, length, band=None):
    """Mean volume in dB, optionally only around one frequency."""
    af = (f"bandpass=f={band}:width_type=h:w=40," if band else "") + "volumedetect"
    log = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(start), "-t", str(length), "-i", str(path),
                          "-vn", "-af", af, "-f", "null", "-"], capture_output=True, text=True).stderr
    return float(re.search(r"mean_volume: (-?[\d.]+)", log)[1])


def frame(path, t, w, h):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    assert len(raw) == w * h * 3
    return lambda x, y: tuple(raw[(y * w + x) * 3:(y * w + x) * 3 + 3])


def test_voice_needs_consent_and_enough_sound(client, tmp_path):
    good = speech(tmp_path)
    assert add_voice(client, good, consent="false").status_code == 422
    assert "at least" in add_voice(client, speech(tmp_path, 3)).json()["detail"]
    junk = tmp_path / "junk"
    junk.write_text("not audio")
    assert add_voice(client, junk).status_code == 422
    assert client.get("/api/voices").json() == []
    assert not list((store.DATA / "voices").glob("*"))  # rejected samples are not kept
    voice = add_voice(client, speech(tmp_path)).json()
    assert voice["consent_at"]
    assert client.delete("/api/voices/" + voice["id"]).status_code == 200
    assert not list((store.DATA / "voices").glob("*"))


def test_other_sites_and_bad_names_are_refused(client):
    assert client.post("/api/projects", json={}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.get("/api/projects", headers={"Host": "evil.example"}).status_code == 400
    p = client.post("/api/projects", json={}).json()
    assert client.get(f"/api/projects/{p['id']}/files/doc.json").status_code == 404
    assert client.get("/api/projects/..%2f..").text.startswith("<!doctype html>")  # just the home page
    assert client.get("/api/projects/not-an-id").status_code == 404
    p["music"] = {"file": "../../etc/passwd"}
    assert client.put("/api/projects/" + p["id"], json=p).status_code == 422


def test_hosted_site_needs_the_password(client, monkeypatch):
    monkeypatch.setattr(auth, "PASSWORD", "correct horse battery")
    monkeypatch.setattr(auth, "_failures", [])
    site = TestClient(client.app, base_url="https://me--voice.modal.run", follow_redirects=False)
    assert site.get("/").headers["location"] == "/login"
    for path in ("/api/voices", "/api/projects", "/api/status"):
        assert site.get(path).status_code == 401
    assert site.get("/app.js").status_code == 303
    assert "not right" in site.post("/login", data={"password": "nope"}).text
    assert site.get("/api/voices").status_code == 401
    r = site.post("/login", data={"password": "correct horse battery"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    assert site.get("/api/voices").status_code == 200
    assert site.post("/api/projects", json={}, headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    good = site.cookies[auth.COOKIE]
    expiry, sign = good.split(".")
    assert not auth.valid_session(f"{int(expiry) + 9}.{sign}") and not auth.valid_session("") and not auth.valid_session("é.é")
    monkeypatch.setattr(auth, "PASSWORD", "changed password")
    assert not auth.valid_session(good)
    for _ in range(10):
        site.post("/login", data={"password": "nope"})
    assert site.post("/login", data={"password": "changed password"}).status_code == 429


def test_iphone_media(client, tmp_path):
    # A flat mid-grey HLG clip, like iPhone HDR video, and a HEIC photo.
    hdr = make(tmp_path / "hdr.mov", "-f", "lavfi", "-i", "color=gray:s=320x240:d=1", "-pix_fmt", "yuv420p10le",
               "-c:v", "libx265", "-x265-params", "log-level=error:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
               "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc")
    assert media.probe(hdr)["hdr"]
    r = media.import_visual(hdr, tmp_path, "v_hdr", lambda p: None)
    assert r["kind"] == "video" and not media.probe(tmp_path / r["file"])["hdr"]
    Image.new("RGB", (64, 48), "red").save(tmp_path / "photo.heic")
    assert media.import_visual(tmp_path / "photo.heic", tmp_path, "v_pic", lambda p: None)["kind"] == "image"


def test_whole_flow(client, wait, tmp_path):
    voice = add_voice(client, speech(tmp_path)).json()
    p = client.post("/api/projects", json={"name": "Leg day!"}).json()
    url = "/api/projects/" + p["id"]
    ask = {"text": "Hello {there} \\N friends", "voice_id": voice["id"]}
    take = wait(client.post(url + "/speak", json=ask))["result"]
    assert take["duration"] == pytest.approx(2.4, abs=0.1)
    assert wait(client.post(url + "/speak", json=ask))["result"] == take
    assert ToneEngine.calls == 1  # reused
    fast = client.get(f"{url}/files/{take['audio']}?speed=2")
    (tmp_path / "fast.wav").write_bytes(fast.content)
    assert media.probe(tmp_path / "fast.wav")["duration"] == pytest.approx(take["duration"] / 2, abs=0.05)
    assert wait(client.post(url + "/speak", json={**ask, "take": 1}))["result"]["audio"] != take["audio"]

    red = make(tmp_path / "red.mp4", "-f", "lavfi", "-i", "color=red:s=640x360:r=25:d=3",
               "-f", "lavfi", "-i", "sine=1000:d=3", "-shortest")
    blue = make(tmp_path / "blue.png", "-f", "lavfi", "-i", "color=blue:s=300x200", "-frames:v", "1")
    song = make(tmp_path / "song.mp3", "-f", "lavfi", "-i", "sine=3000:d=1.5")
    visuals = []
    for f, length in ((red, 2), (blue, 1.5)):
        r = wait(client.post(url + "/media", data={"kind": "visual"}, files={"file": (f.name, f.read_bytes())}))
        visuals.append({**r["result"], "length": length})
    assert visuals[0]["has_audio"] and visuals[1]["kind"] == "image"
    music = wait(client.post(url + "/media", data={"kind": "music"}, files={"file": ("s.mp3", song.read_bytes())}))
    bad = wait(client.post(url + "/media", data={"kind": "visual"}, files={"file": ("x.mp4", b"junk")}))
    assert bad["state"] == "failed"

    p.update(visuals=visuals, music=music["result"], segments=[
        {"id": "a" * 12, "text": ask["text"], "voice_id": voice["id"], "start": 3, "speed": 1.2, "placed": True, **take}])
    assert client.put(url, json=p).status_code == 200
    done = wait(client.post(url + "/export"))
    assert done["state"] == "done", done["message"]
    folder = store.project_dir(p["id"]) / "exports"
    mp4 = folder / done["result"]["video"]
    assert mp4.name.startswith("leg-day-")

    total = 3 + take["duration"] / 1.2  # the voice outlasts the clips
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", mp4],
                                     capture_output=True, text=True).stdout)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"], video["pix_fmt"]) == (1080, 1920, "yuv420p")
    for s in info["streams"]:
        assert float(s["duration"]) == pytest.approx(total, abs=0.06)
    assert "AI-generated" in info["format"]["tags"]["comment"]

    px = frame(mp4, 1, 1080, 1920)(540, 300)
    assert px[0] > 200 and px[2] < 60
    px = frame(mp4, 2.5, 1080, 1920)(540, 300)
    assert px[2] > 200 and px[0] < 60
    at = frame(mp4, 4, 1080, 1920)
    assert max(at(540, 300)) < 50  # background after the clips
    white = [x for x in range(90, 990) for y in range(1320, 1370, 6) if min(at(x, y)) > 230]
    assert len(white) > 30  # caption is drawn at 70 %
    assert min(white) + max(white) == pytest.approx(1080, abs=60)  # and centred

    assert level(mp4, 0.5, 1, 1000) > level(mp4, 2.3, 0.5, 1000) + 20  # clip sound stops with its clip
    assert level(mp4, 3.3, 1, 440) > level(mp4, 1, 1, 440) + 20  # voice starts on time
    assert level(mp4, 2.2, 0.6, 3000) > level(mp4, 3.4, 0.5, 3000) + 5  # music looped, then ducked
    wav = folder / done["result"]["voice"]
    assert level(wav, 0, 2.8) < -80 and level(wav, 3.2, 1) > -30  # voices only
    assert (folder / done["result"]["captions"]).read_text().startswith("1\n00:00:03,000 --> ")


def test_empty_export_is_explained(client, wait):
    p = client.post("/api/projects", json={}).json()
    assert "Nothing to export" in wait(client.post(f"/api/projects/{p['id']}/export"))["message"]


def test_split_text_keeps_every_word():
    text = "One two. " * 80 + "x" * 700 + " Dr. Lee said 3.5! " + "word " * 100
    parts = engines.split_text(text)
    assert max(map(len, parts)) <= engines.MAX_CHARS
    assert re.sub(r"\s", "", "".join(parts)) == re.sub(r"\s", "", text)
    assert engines.split_text(" ... ") == []


CAPTIONS = ["Keep your knees over your toes, then drive up. Good!", "你好,今天我们练习深蹲。Ready 开始", "one",
            "  spaced   out\nwords ", "Supercalifragilisticexpialidocious is long 💪🏽 ok", ""]


def test_caption_chunks_cover_the_line():
    for text in CAPTIONS[:-1]:
        c = media.chunks(text, "phrase")
        assert c[0][1] == 0 and c[-1][2] == pytest.approx(1)
        assert all(a[2] == pytest.approx(b[1]) for a, b in zip(c, c[1:]))


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_preview_captions_match_export():
    js = open("static/app.js", encoding="utf-8").read()
    fn = js[js.index("function captionChunks"):js.index("function loop()")]
    out = subprocess.run(["node", "-e", fn + "console.log(JSON.stringify(JSON.parse(process.argv[1]).map(t=>captionChunks(t,'phrase'))))",
                          json.dumps(CAPTIONS)], capture_output=True, text=True, check=True, encoding="utf-8").stdout
    for ours, theirs in zip([media.chunks(t, "phrase") for t in CAPTIONS], json.loads(out)):
        assert [c[0] for c in ours] == [c[0] for c in theirs]
        assert [c[1] for c in ours] == pytest.approx([c[1] for c in theirs])


def test_clock_rounds_without_overflow():
    seg = Segment(id="a" * 12, text="hi", start=59.9996, audio="t_" + "a" * 20 + ".wav", duration=3600)
    assert media.srt(Project(id="b" * 12, segments=[seg])).split("\n")[1] == "00:01:00,000 --> 01:01:00,000"


def test_elevenlabs_requests(client, tmp_path, monkeypatch):
    seen = []

    def fake(method, url, **kw):
        seen.append((method, url, kw))
        body = {"json": {"voice_id": "abc"}} if url.endswith("/voices/add") else {"content": b"mp3"}
        return httpx.Response(200, **body)

    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    monkeypatch.setattr(engines.httpx, "request", fake)
    v = Voice(**add_voice(client, speech(tmp_path), engine="elevenlabs").json())
    e = engines.ENGINES["elevenlabs"]
    for _ in range(2):
        e.speak(store.load_voice(v.id), "Hi", 0.3, 7, tmp_path / "o", lambda *a: None)
    assert client.delete("/api/voices/" + v.id).status_code == 200
    base = "https://api.elevenlabs.io/v1"
    assert [s[:2] for s in seen] == [("POST", base + "/voices/add"), ("POST", base + "/text-to-speech/abc"),
                                     ("POST", base + "/text-to-speech/abc"), ("DELETE", base + "/voices/abc")]
    assert seen[1][2]["headers"] == {"xi-api-key": "k"}
    assert seen[1][2]["json"]["voice_settings"]["stability"] == pytest.approx(0.7)
