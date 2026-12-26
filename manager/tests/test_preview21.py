"""Catalog reconciliation with generated media only."""
import shutil
import subprocess
import sqlite3

import pytest
from fastapi.testclient import TestClient
from test_manager import env, first
from jiayin_manager.files import sha


def generate(app, root, filename, *args):
    exe = shutil.which("ffmpeg")
    if not exe or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg required")
    path = root / filename
    subprocess.run([exe, "-v", "error", "-nostdin", "-i", str(root / first(app)["path"]),
                    *args, str(path)], check=True)
    return path


def test_asf_and_mislabel(env):
    app, client, root = env
    path = generate(app, root, "song.WMA", "-ar", "44100", "-ac", "2", "-c:a", "wmav2",
                    "-metadata", "title=Generated", "-metadata", "artist=Singer")
    wrong = root / "wrong.mp3"
    wrong.write_bytes(b"ID3\x03\0\0\0\0\0\0" + path.read_bytes())
    initial = sha(wrong)
    scan = app.state.library.scan()
    assert scan["errors"][0]["error"] == "FormatMismatch"
    track = next(r for r in app.state.store.all("track") if r["path"] == path.name)
    assert track["metadata"]["title"] == "Generated" and track["metadata"]["artist_credit"] == "Singer"
    assert track["inspection"]["read_only"] and track["duration"] > 0
    with pytest.raises(ValueError, match="WMA"):
        app.state.library.draft([track["id"]], {"title": "change"})
    report = client.get("/api/library-health").json()
    assert report["remote"] is None and report["issues"][0]["kind"] == "file"
    assert sha(wrong) == initial
    wrong.write_bytes(b"fLaC")
    assert client.post("/api/library-health/recheck", json={"path": wrong.name}).json()["status"] == "error"
    assert len(client.get("/api/library-health").json()["issues"]) == 1


def test_video_and_audio_only_upgrade(env):
    app, client, root = env
    video = generate(app, root, "clip.mp4", "-f", "lavfi", "-i", "color=size=64x64:duration=1",
                     "-c:v", "mpeg4", "-c:a", "aac", "-shortest")
    audio = generate(app, root, "song.mp4", "-c:a", "aac")
    baseline = sha(video)
    previous = first(app).copy()
    from jiayin_manager.catalog import file_stamp
    previous.update(id="oldvideo", path=video.name, stamp=file_stamp(video))
    previous.pop("media_checked", None)
    app.state.store.put("track", "oldvideo", previous)
    for _ in range(2):
        result = app.state.library.scan()
        assert result["videos"] == [video.name] and result["count"] == 9
        assert not result["errors"] and sha(video) == baseline
    assert app.state.store.get("track", "oldvideo")["missing"]
    assert not any(x["file_id"] == "oldvideo" for x in app.state.library.findings())
    assert client.get("/api/library-health").json()["issues"][0]["kind"] == "video"
    shutil.copyfile(audio, video)
    assert client.post("/api/library-health/recheck", json={"path": video.name}).json()["status"] == "audio"
    assert not client.get("/api/library-health").json()["issues"]
    assert not app.state.store.get("track", "oldvideo").get("video")


def test_safe_single_rescan(env):
    app, client, root = env
    target = root / "repair.wav"
    target.write_bytes(b"bad")
    app.state.library.scan()
    prev = first(app)
    shutil.copyfile(root / prev["path"], target)
    assert TestClient(app).get("/api/library-health").status_code == 401
    for name in ("../repair.wav", "unindexed.wav", "/absolute.wav", ".hidden.wav", "bad.txt"):
        assert client.post("/api/library-health/recheck", json={"path": name}).status_code == 409
    for _ in range(2):
        assert client.post("/api/library-health/recheck", json={"path": target.name}).json()["status"] == "audio"
    assert first(app) == prev
    health = client.get("/api/library-health").json()
    assert not health["issues"] and health["local"] == 9


def test_health_detects_size_and_identity_without_writes(env, tmp_path, monkeypatch):
    app, client, _ = env
    row = first(app)
    store = app.state.store
    row["server_id"] = "id"
    store.put("track", row["id"], row)
    store.put("config", "navidrome", {"url": "https://music.example.org"})
    path = tmp_path / "fixture.db"
    monkeypatch.setenv("JIAYIN_NAVIDROME_DB", str(path))
    song = {"id": "id", "size": row["size"] + 1, "duration": row["duration"], "path": "virtual"}
    app.state.navidrome.catalog = lambda: [song]
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE media_file(id TEXT,path TEXT,duration REAL,size INTEGER)")
        db.execute("INSERT INTO media_file VALUES(?,?,?,?)", ("id", row["path"], row["duration"], song["size"]))
    old = sha(path)
    result = client.get("/api/library-health").json()
    assert result["matched"] == 0 and result["physical"]
    assert any("大小不同" in issue["detail"] for issue in result["issues"])
    assert first(app) == row and sha(path) == old
    song["size"] = row["size"]
    with sqlite3.connect(path) as db:
        db.execute("UPDATE media_file SET size=?", (song["size"],))
    assert client.get("/api/library-health").json()["matched"] == 1
