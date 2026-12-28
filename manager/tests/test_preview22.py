"""Synthetic fixtures only. No NAS, history, or client IDs required."""
from test_manager import env
from test_preview21 import generate
from test_corrections import setup, pair
from jiayin_manager.files import sha
from jiayin_manager import playback_health


def test_integrity_is_readonly_cached_and_handles_appended_tags(env, monkeypatch):
    app, c, root = env
    good = generate(app, root, "good.flac", "-c:a", "flac")
    with good.open("ab") as f:
        f.write(b"tag footer" * 7)
    bad = generate(app, root, "incomplete.flac", "-c:a", "flac")
    bad.write_bytes(bad.read_bytes()[:-180])
    generate(app, root, "legacy.wma", "-c:a", "wmav2")
    app.state.library.scan()
    before = {f: sha(f) for f in root.rglob("*") if f.is_file()}
    endpoint = "/api/audio-health"
    assert c.get(endpoint).json()["checked"] == 0
    c.post(endpoint).raise_for_status()
    data = c.get(endpoint).json()
    assert data["task"]["state"] == "completed"
    assert any(i["kind"] == "compat" and i["path"] == "legacy.wma" for i in data["issues"])
    assert any(i["kind"] == "integrity" and i["path"] == "incomplete.flac" for i in data["issues"])
    assert not any(i["path"] == "good.flac" for i in data["issues"])
    assert before == {f: sha(f) for f in root.rglob("*") if f.is_file()}
    calls = []
    monkeypatch.setattr(playback_health, "audio_hash", lambda p: calls.append(p))
    c.post(endpoint).raise_for_status()
    assert good not in calls
    good.write_bytes(good.read_bytes()[:-1])
    c.post(endpoint).raise_for_status()
    assert any(i["kind"] == "unknown" and i["path"] == good.name for i in c.get(endpoint).json()["issues"])
    assert c.post(endpoint, params={"file_id": "../invalid"}).status_code == 409


def test_health_pause_resume_and_exclusion(env, monkeypatch):
    app, c, root = env
    endpoint = "/api/audio-health"
    def suspend(path):
        assert c.post(endpoint).status_code == 409
        c.post(endpoint + "/pause").raise_for_status()
    monkeypatch.setattr(playback_health, "audio_hash", suspend)
    c.post(endpoint).raise_for_status()
    data = c.get(endpoint + "/status").json()
    assert data["done"] == 1 and data["state"] == "paused"
    monkeypatch.setattr(playback_health, "audio_hash", lambda p: None)
    c.post(endpoint).raise_for_status()
    assert c.get(endpoint + "/status").json()["state"] == "completed"


def test_only_authorized_member_can_report_visible_song(setup):
    app, admin, _, _ = setup
    api = "/api/member/playback-issues"
    event = dict(song="s1", category="decode", position=5120, action="fallback", source="raw")
    assert admin.post(api, json=event).status_code == 401
    readonly, _ = pair(app, admin, username="bob", role="readonly")
    assert readonly.post(api, json={**event, "song": "s2"}).status_code == 403
    member, _ = pair(app, admin)
    assert member.post(api, json={**event, "song": "s2"}).status_code in (403, 409)
    assert member.post(api, json={**event, "category": "arbitrary text"}).status_code == 422
    assert member.post(api, json={**event, "path": "private"}).status_code == 422
    member.post(api, json=event).raise_for_status()
    def latest():
        return [i for i in admin.get("/api/audio-health").json()["issues"] if i["kind"] == "incident"]
    row, = latest()
    assert "5 秒" in row["detail"]
    resolve = "/api/audio-health/resolve"
    old = {"file_id": row["id"], "revision": row["revision"]}
    member.post(api, json=event).raise_for_status()
    assert admin.post(resolve, params=old).status_code == 409
    row, = latest()
    admin.post(resolve, params={**old, "revision": row["revision"]}).raise_for_status()
    assert not latest()


def test_audit_rejects_untrusted_paths_and_recovers_interrupted_task(env, monkeypatch):
    from jiayin_manager.app import create_app
    app, admin, root = env
    store = app.state.store
    row = store.all("track")[0]
    row["path"] = "../outside.wav"
    store.put("track", row["id"], row)
    called = []
    monkeypatch.setattr(playback_health, "audio_hash", lambda p: called.append(p))
    admin.post("/api/audio-health", params={"file_id": row["id"]}).raise_for_status()
    assert not called
    assert store.get("audio-result", row["id"])["state"] == "unchecked"
    store.put("audio-status", "audio-audit", {"state": "running"})
    restarted = create_app(root, store.path)
    assert restarted.state.store.get("audio-status", "audio-audit")["state"] == "interrupted"
