"""Generated, isolated libraries only."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest

from test_corrections import setup, pair
from test_manager import env, first, apply_one
from test_ownership import draft, submit, approve
from jiayin_manager.app import create_app
from jiayin_manager.files import sha
from jiayin_manager.lyrics import parse, lyrics_match
from jiayin_manager.store import stamp


def pending(client, **patch):
    data = {"ids": ["s1"], "values": {"title": "Edited"}, **patch}
    item = client.post("/api/member/corrections/preview", json=data).json()
    assert client.post("/api/member/corrections/"+item["id"]+"/submit").status_code == 200
    return item


def fixture_service(app):
    nav = app.state.navidrome
    nav.capture = lambda: {}
    nav.backup_database = lambda _: None
    nav.start_scan = lambda: {}
    return nav


def server(row):
    m = row["metadata"]
    return dict(id=row["server_id"], title=m["title"], album=m["album"], duration=row["duration"],
                artists=[{"name": a} for a in m["artists"]], artist=m["artist_credit"],
                genres=[{"name": g} for g in m["genres"]])


def test_atomic_failed_preview_and_empty_approval(setup):
    app, admin, root, rows = setup
    client, _ = pair(app, admin)
    audio = root / rows[0]["path"]
    audio.with_suffix(".flac").touch()
    response = client.post("/api/member/corrections/preview",
                           json={"ids": ["s1"], "values": {"title": "New"}, "lyrics": "Original"})
    assert response.status_code == 409
    store = app.state.store
    assert not store.all("change") and not store.all("correction")
    item = pending(client)
    for chosen in ([], item["ids"]*2, ["other"]):
        assert admin.post("/api/corrections/"+item["id"]+"/review",
                          json={"accept": True, "change_ids": chosen}).status_code == 409
    assert admin.post("/api/jobs", json={"ids": item["ids"]}).status_code == 409
    assert not store.all("job")
    assert client.post("/api/member/corrections/"+item["id"]+"/withdraw").status_code == 200
    assert store.get("change", item["ids"][0])["status"] == "rejected"


def test_no_partial_approval_if_db_fails(setup, monkeypatch):
    app, admin, _, _ = setup
    client, _ = pair(app, admin)
    item = pending(client, values={"title": "Edited", "genres": ["Jazz"]})
    store = app.state.store
    previous = store.get("change", item["ids"][0])
    original = store.put

    def interrupt(kind, key, value):
        if kind == "correction":
            raise ValueError("interrupt")
        return original(kind, key, value)

    monkeypatch.setattr(store, "put", interrupt)
    response = admin.post("/api/corrections/"+item["id"]+"/review",
                          json={"accept": True, "fields": {item["ids"][0]: ["title"]}})
    assert response.status_code == 409 and previous == store.get("change", previous["id"])
    assert store.get("correction", item["id"])["status"] == "pending"


def test_partial_review_waits_only_for_selected_song_and_recovers(setup):
    app, admin, root, rows = setup
    fixture_service(app)
    store = app.state.store
    item = admin.post("/api/corrections/preview", json={"ids": ["s1", "s2"], "values": {"album": "Edit"}}).json()
    store.put("correction", item["id"], {**store.get("correction", item["id"]), "status": "pending"})
    store.put("playback-lease", "d", {"ids": ["s2"], "expires": stamp()+100})
    result = admin.post("/api/corrections/"+item["id"]+"/review", json={"accept": True, "change_ids": item["ids"][:1]})
    assert result.status_code == 200
    finished = store.get("correction", item["id"])
    assert finished["status"] == "awaiting_scan"
    assert store.get("track", rows[1]["id"]) == rows[1]
    store.put("correction", item["id"], {**finished, "status": "executing"})
    restarted = create_app(root, store.path)
    assert restarted.state.store.get("correction", item["id"])["status"] == "awaiting_scan"
    assert len(restarted.state.store.all("job")) == 1


def test_playback_starts_during_backup_and_blocks_undo(setup, monkeypatch):
    app, _, root, rows = setup
    lib, store = app.state.library, app.state.store
    row = rows[0]
    path = root / row["path"]
    original = lib._stage_effect

    def start_playback(*args, **kwargs):
        effect = original(*args, **kwargs)
        for device in ("a", "b"):
            store.put("playback-lease", device, {"ids": ["s1"], "expires": stamp()+45})
        return effect

    monkeypatch.setattr(lib, "_stage_effect", start_playback)
    change = lib.draft([row["id"]], {"title": "Example"})[0]
    job = lib.job([change["id"]])
    lib.run(job["id"])
    assert store.get("job", job["id"])["status"] == "waiting_playback"
    assert sha(path) == row["hash"]
    store.delete("playback-lease", "a")
    lib.run(job["id"])
    assert sha(path) == row["hash"]
    store.delete("playback-lease", "b")
    lib.run(job["id"])
    assert sha(path) != row["hash"]
    store.put("playback-lease", "c", {"ids": ["s1"], "expires": stamp()+30})
    undo = lib.job([change["id"]], True)
    lib.run(undo["id"])
    assert store.get("job", undo["id"])["status"] == "waiting_playback"
    store.delete("playback-lease", "c")
    lib.run(undo["id"])
    assert sha(path) == row["hash"]


def test_older_task_cannot_publish_later_change_and_no_full_lookup(setup):
    app, _, _, _ = setup
    store, nav = app.state.store, app.state.navidrome
    _, a = apply_one(app, {"title": "version A"})
    _, b = apply_one(app, {"title": "version B"})
    current = server(first(app))
    catalog = {str(i): {"id":str(i)} for i in range(9999)}
    catalog[current["id"]] = current
    calls = []
    def read(method, params=None):
        calls.append(method)
        return {"song": catalog[params["id"]]} if method == "getSong" else {"scanStatus": {}}
    nav.request = read
    store.put("server-state-job", b["id"], {"playlists": {str(i): {"ids": []} for i in range(20)}})
    assert not nav.verify(a["id"])[0]["ok"] and not store.publications(0)
    calls.clear()
    assert nav.verify(b["id"])[0]["ok"] and calls == ["getScanStatus", "getSong"]
    assert store.publications(0)[0]["published_metadata"]["title"] == "version B"
    assert nav.verify(b["id"])[0]["ok"] and store.get("revision", "counter") == 1
    current["title"] = "mismatch"
    assert not nav.verify(b["id"])[0]["ok"]
    assert store.get("job", b["id"])["status"] == "awaiting_scan"
    assert not first(app)["scan_verified"] and store.get("revision", "counter") == 1


@pytest.mark.parametrize("field,value,wrong", [("track","8",{"track":1}), ("disc","3",{"discNumber":1}),
    ("date","2011",{"year":2013}), ("artists",["New"],{"artists":[], "artist":"Old"}),
    ("genres",["Dance"],{"genres":[], "genre":"Rock"})])
def test_single_field_mismatch_blocks_publication(setup, field, value, wrong):
    app, _, _, _ = setup
    _, job = apply_one(app, {field:value})
    nav = app.state.navidrome
    nav.request = lambda *args: {"song": {**server(first(app)), **wrong}}
    assert not nav.verify(job["id"])[0]["ok"]
    assert not app.state.store.publications(0)


@pytest.mark.parametrize("tail", ["[00:1.2]bad", "[00:60]bad", "]tail", "[00:10", "tail", "[00:14.3456]bad"])
def test_no_discarding_unparsed_text(tail):
    text = "[00:00]one\n"+tail
    assert parse(text)["errors"] == [2]
    assert not lyrics_match(text, [{"line": [{"start": 0, "value": "one"}]}])


def test_duplicate_cues_and_offset():
    text = "[ar:demo]\n[offset:100]\n[00:01.1][00:02.1]one\n[00:02.10]two"
    assert lyrics_match(text, [{"line": [{"start":1000,"value":"one"},{"start":2000,"value":"two\none"}]}])


def test_translation_cannot_reuse_original_and_undo_reads_remote(setup):
    app, _, _, rows = setup
    row = rows[0]
    lib, store, nav = app.state.library, app.state.store, app.state.navidrome
    song = server(row)
    store.put("server-before",row["id"],song)
    ids = [lib.lyric_draft(row["id"], "[00:01]test", "test", t)["id"] for t in (False, True)]
    job = lib.job(ids)
    lib.run(job["id"])
    tracks = [{"line":[{"start":1000, "value":"test"}]}]
    calls = []
    def request(method, params=None):
        calls.append(method)
        return {"song":song,"lyricsList":{"structuredLyrics":tracks}}
    nav.request = request
    assert not nav.verify(job["id"])[0]["ok"]
    tracks.append(tracks[0])
    assert nav.verify(job["id"])[0]["ok"]
    undo = lib.job(ids[::-1], True)
    lib.run(undo["id"])
    calls.clear()
    assert not nav.verify(undo["id"])[0]["ok"]
    assert "getLyricsBySongId" in calls


def test_move_undo_checks_new_shared_sidecar(env):
    app, _, root = env
    lib, store = app.state.library, app.state.store
    row = first(app)
    store.put("track",row["id"],{**row,"scan_verified":True})
    c = lib.move_draft([row["id"]])[0]
    lib.run(lib.job([c["id"]])["id"])
    path = root/c["destination"]
    path.with_suffix(".flac").touch()
    undo = lib.job([c["id"]], True)
    lib.run(undo["id"])
    assert store.get("job",undo["id"])["status"] == "failed"
    assert path.exists() and path.with_suffix(".lrc").exists()


def test_transient_read_failure_and_empty_mount_keep_bindings(setup, monkeypatch):
    app, _, root, rows = setup
    lib, store = app.state.library, app.state.store
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError()
        patch.setattr("jiayin_manager.library.read_metadata", fail)
        lib.scan(full=True)
        row = store.get("track", rows[0]["id"])
        assert row["read_error"] and not row["missing"] and row["server_id"] == "s1"
        with pytest.raises(ValueError):
            lib.draft([row["id"]], {"album":"temporary"})
    lib.scan()
    assert lib.track(row["id"])["hash"] == rows[0]["hash"]
    with monkeypatch.context() as patch:
        patch.setattr("jiayin_manager.library.os.walk", lambda *a,**k: iter(()))
        lib.scan()
        assert not store.get("track", row["id"])["missing"]


def test_history_cursor_summary_and_revision(setup):
    app, admin, _, _ = setup
    app.state.store.put_many(("correction",str(i),{"id":str(i),"username":"demo","status":"pending",
        "preview":[{"kind":"lyrics","title":"test","values":{"lyrics":"a"*4000}}]}) for i in range(1000))
    page = admin.get("/api/corrections?page=true&limit=1000")
    assert len(page.content)<100000 and len(page.json()["items"])==50
    assert "values" not in page.text
    revision = page.json()["revision"]
    assert admin.get("/api/corrections?page=true&revision="+revision).json()["unchanged"]
    cursor = page.json()["next"]
    ids = {v["id"] for v in page.json()["items"]}
    app.state.store.put("correction","999",{**app.state.store.get("correction","999"),"status":"rejected"})
    while cursor:
        body = admin.get("/api/corrections?page=true&cursor="+str(cursor)).json()
        ids.update(v["id"] for v in body["items"])
        cursor = body["next"]
    assert len(ids)==1000
    print("first page bytes",len(page.content))


def test_two_reviews_in_parallel_100_rounds(setup):
    app, admin, _, _ = setup
    client, _ = pair(app,admin)
    with ThreadPoolExecutor(max_workers=2) as pool:
        for n in range(100):
            item = pending(client)
            group = draft(client,request_id="generated-request-"+str(n))
            submit(client,group)
            barrier = Barrier(2)
            def metadata():
                barrier.wait(timeout=5)
                return admin.post("/api/corrections/"+item["id"]+"/review",json={"accept":False})
            def ownership():
                barrier.wait(timeout=5)
                return approve(admin,group)
            results = [pool.submit(f) for f in (metadata,ownership)]
            assert [x.result(timeout=10).status_code for x in results] == [200,200]
    assert app.state.store.get("ownership-meta","counter") == 100
    assert not app.state.store.all("job")


def test_backup_restores_ownership_and_identity_but_no_auth(setup,tmp_path,monkeypatch):
    import sys
    from jiayin_manager.__main__ import main
    from jiayin_manager.store import Store
    app, admin, _, rows = setup
    client, _ = pair(app,admin)
    group = draft(client)
    submit(client,group)
    approve(admin,group)
    store = app.state.store
    store.put("server-before",rows[0]["id"],server(rows[0]))
    archive = tmp_path/"export.zip"
    archive.write_bytes(admin.get("/api/backup").content)
    target = tmp_path/"import"
    monkeypatch.setattr(sys,"argv",["manager","restore",str(archive),str(target)])
    main()
    restored = Store(target)
    assert not restored.all("secret") and not restored.all("auth")
    for kind in ("server-before","ownership","ownership-meta","ownership-request"):
        assert restored.keyed(kind)==store.keyed(kind)


def test_full_check_cannot_reopen_undone_correction(setup):
    app, admin, _, rows = setup
    store = app.state.store
    nav = fixture_service(app)
    user,_ = pair(app,admin)
    item = pending(user)
    admin.post("/api/corrections/"+item["id"]+"/review",json={"accept":True})
    song = server(app.state.library.track(rows[0]["id"]))
    nav.request=lambda *args: {"song":song}
    nav.catalog=lambda: [song]
    job_id = store.get("correction",item["id"])["job_id"]
    assert nav.verify(job_id)[0]["ok"]
    undo = app.state.library.job(item["ids"],True)
    app.state.library.run(undo["id"])
    song.update(server(rows[0]))
    assert nav.verify(undo["id"])[0]["ok"]
    assert admin.post("/api/navidrome/verify").status_code==200
    assert store.get("correction",item["id"])["status"]=="undone"
    assert not nav.verify(job_id)[0]["ok"]
    assert store.get("correction",item["id"])["status"]=="undone"


def test_unavailable_fingerprint_fails_before_scheduling(setup, monkeypatch):
    app, admin, _, rows = setup
    monkeypatch.setattr("jiayin_manager.studio.has_fingerprint", lambda: False)
    assert admin.get("/api/studio").json()["fingerprint_available"] is False
    assert admin.post("/api/studio/tasks/fingerprint", json={"ids":[rows[0]["id"]]}).status_code == 409
    assert not app.state.store.all("task")


def test_partial_batch_and_group_publication(setup):
    app, _, _, rows = setup
    lib, store, nav = app.state.library, app.state.store, app.state.navidrome
    ids = [r["id"] for r in rows[:2]]
    def reply(method,params=None):
        if method=="getScanStatus":
            return {}
        song = server(store.bound_tracks(params["id"])[0])
        if song["id"]=="s2":
            song["title"]="other"
        return {"song":song}
    nav.request = reply
    for patch, count in (({"genres":["Generated"]},1),({"album":"New"},0)):
        changes=lib.draft(ids,patch)
        job=lib.job([c["id"] for c in changes])
        lib.run(job["id"])
        assert sum(r["ok"] for r in nav.verify(job["id"])) == count
        assert store.get("job",job["id"])["status"]=="awaiting_scan"


def test_old_unlinked_drafts_are_read_only(env):
    app,_,root = env
    lib,store=app.state.library,app.state.store
    c=lib.draft([first(app)["id"]],{"title":"Old"})[0]
    c.pop("origin_version")
    store.put("change",c["id"],c)
    restarted=create_app(root,store.path)
    assert store.get("change",c["id"])["status"]=="legacy_review"
    with pytest.raises(ValueError):
        restarted.state.library.job([c["id"]])


def test_persisted_progress_after_crash(setup):
    app, _, root, rows = setup
    lib, store = app.state.library, app.state.store
    c=lib.draft([rows[0]["id"]],{"title":"New"})[0]
    job=lib.job([c["id"]])
    lib.run(job["id"])
    store.put("job",job["id"],{**job,"status":"running","results":{}})
    restarted=create_app(root,store.path)
    restored=restarted.state.store.get("job",job["id"])
    assert restored["status"]=="awaiting_scan" and restored["results"][c["id"]]["ok"]
    assert rows[0]["id"] in restored["versions"]


def test_mutation_during_lyrics_check_never_publishes(setup):
    app, _, root, rows = setup
    row = rows[0]
    lib, store, nav = app.state.library, app.state.store, app.state.navidrome
    song=server(row)
    store.put("server-before",row["id"],song)
    c=lib.lyric_draft(row["id"],"[00:01]sample","test")
    job=lib.job([c["id"]])
    lib.run(job["id"])
    def request(method, params=None):
        if method=="getLyricsBySongId":
            (root/c["path"]).write_text("[00:02]other",encoding="utf8")
        return {"song":song, "lyricsList":{"structuredLyrics":[{"line":[{"start":1000,"value":"sample"}]}]}}
    nav.request=request
    assert not nav.verify(job["id"])[0]["ok"] and not store.publications(0)
