import shutil

import pytest
from fastapi.testclient import TestClient

from jiayin_manager.__main__ import generated_demo
from jiayin_manager.app import create_app
from jiayin_manager.catalog import group_report
from jiayin_manager.files import sha, write_metadata
from jiayin_manager.studio import compare_album


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "music"
    generated_demo(root)
    for i, path in enumerate(sorted(root.rglob("*.wav")), 1):
        write_metadata(path, {"title":f"Track {i}", "artists":["Alice"], "album":"Demo", "track":str(i),
                              "album_artists":["Alice"], "album_version":"", "genres":[], "date":"2020"})
    app = create_app(root, tmp_path / "state", "generated-pass-123")
    api = TestClient(app, headers={"X-Jiayin-Request":"1"})
    assert api.get("/api/studio").status_code == 401
    assert api.post("/api/login", json={"password":"generated-pass-123"}).is_success
    app.state.library.scan()
    store = app.state.store
    rows = store.all("track")
    for i, r in enumerate(rows):
        r["server_id"] = "server" + str(i)
        store.put("track",r["id"],r)
    candidate = {"id":"test", "source":"qq", "kind":"album",
                 "values":{"album":"Demo","genres":["Pop"],"album_artists":["Alice"],"date":"2020-01-01"},
                 "tracks":[{"title":r["metadata"]["title"], "disc":1, "track":r["metadata"]["track"],
                            "artists":["Alice"],"duration":r["duration"]} for r in rows]}
    store.put("music-candidate","test",candidate)
    return api,app,rows,candidate


def test_comparison_guards(setup):
    api,app,rows,candidate = setup
    group = api.get("/api/studio").json()["items"][0]["id"]
    report = api.get("/api/studio/compare/"+group+"/test").json()
    assert len(report["items"]) == 8
    assert all(item["values"] == {"genres":["Pop"]} for item in report["items"])
    assert app.state.album_evidence("test", rows[0])["source"] == "qq"
    payload = {"group":group, "ids":[rows[0]["id"]], "fields":["genres"],"candidate":"test","preview":report["preview"]}
    assert api.post("/api/studio/drafts",json={**payload,"ids":["other"]}).status_code == 409
    assert api.post("/api/studio/drafts",json={**payload,"fields":["title"]}).status_code == 422
    drafts = api.post("/api/studio/drafts",json=payload).json()
    assert len(drafts)==1 and drafts[0]["source"]=="album"
    row = rows[0]
    file = app.state.library.root / row["path"]
    assert sha(file)==row["hash"]
    task = api.post("/api/studio/tasks/prepare",json={"ids":[drafts[0]["id"]]}).json()
    assert app.state.store.get("task",task["id"])["status"] == "awaiting_scan"
    assert sha(file)!=row["hash"]
    assert api.post("/api/studio/drafts",json=payload).status_code == 409
    job = api.post("/api/jobs/undo",json={"ids":[drafts[0]["id"]]}).json()
    api.post("/api/jobs/"+job["id"]+"/resume")
    assert sha(file)==row["hash"]


def test_candidate_never_guesses_duplicate_titles_or_variants(setup):
    _,_,rows,c = setup
    c["tracks"][0]["duration"] += 24
    c["tracks"][1]["artists"] = ["Other"]
    c["tracks"].append(c["tracks"][2])
    rows[3]["locks"] = ["genres"]
    report = compare_album(rows,c)
    assert all(x["status"]=="conflict" and not x["values"] for x in report["items"][:3])
    assert not report["items"][3]["values"]
    assert all(x["status"]=="review" for x in report["items"][4:])


def test_shared_changes_do_not_modify_files(setup):
    api,app,rows,_ = setup
    group = api.get("/api/studio").json()["items"][0]["id"]
    ids = [r["id"] for r in rows[:2]]
    payload = {"ids":ids, "group":group, "kind":"workId"}
    assert api.post("/api/studio/relations",json={**payload,"kind":"sharedRecording"}).status_code==409
    event = api.post("/api/studio/relations",json=payload).json()
    assert len(app.state.store.publications(0))==2
    assert len({app.state.library.track(i)["relationships"]["workId"] for i in ids})==1
    assert api.post("/api/studio/undo/"+event["id"]).is_success
    assert api.post("/api/studio/undo/"+event["id"]).status_code==409
    for row in rows:
        assert sha(app.state.library.root / row["path"])==row["hash"]
    assert api.post("/api/studio/group/"+group+"/ignore?ignored=true").is_success
    assert api.get("/api/studio").json()["total"]==0
    assert api.get("/api/studio?ignored=true").json()["total"]==1


def test_scan_incremental_and_group_identity(setup,monkeypatch):
    api,app,rows,_ = setup
    assert api.get("/api/tracks?q=track%201").json()["total"]==1
    original = app.state.store.track_revision()
    app.state.library.scan()
    assert original==app.state.store.track_revision()
    rows[1]["metadata"]["track"]=rows[0]["metadata"]["track"]
    rows[2]["metadata"].update(title=rows[0]["metadata"]["title"],album="New")
    rows[2]["duration"]+=5
    groups = group_report(rows,{})
    assert len(groups["collision"])==1
    assert groups["versions"][0]["duration_conflict"]
    assert len(groups["albums"])==2
    path = (app.state.library.root / rows[0]["path"]).with_suffix(".lrc")
    path.write_bytes(b"[00:08]late\n[00:01]early")
    app.state.library.scan()
    assert api.get("/api/studio?kind=lyrics_timeline").json()["total"]>=1


@pytest.mark.skipif(not shutil.which("ffmpeg"),reason="Linux container test")
def test_local_fingerprint_cache(setup):
    api,app,rows,_=setup
    from jiayin_manager.studio import has_fingerprint
    result=api.post("/api/studio/tasks/fingerprint",json={"ids":[rows[0]["id"]]})
    if not has_fingerprint():
        assert result.status_code == 409 and "Chromaprint" in result.text
        assert not app.state.store.all("task")
        return
    task=result.json()
    assert app.state.store.get("task",task["id"])["status"]=="completed"
    assert app.state.store.get("fingerprint",rows[0]["id"])["pcm"]


def test_batch_100_on_copies(tmp_path):
    source = tmp_path / "generated"
    generated_demo(source)
    root = tmp_path / "copies"
    root.mkdir()
    for index in range(100):
        shutil.copyfile(next(source.rglob("*.wav")), root / f"{index:03}.wav")
    app = create_app(root, tmp_path / "data", "generated-pass-123")
    lib = app.state.library
    assert lib.scan()["count"] == 100
    rows = app.state.store.all("track")
    drafts = lib.draft([r["id"] for r in rows], {"region":"其他"})
    job = lib.job([d["id"] for d in drafts])
    lib.run(job["id"])
    assert all(lib.track(r["id"])["metadata"]["region"]=="其他" for r in rows)
    undo = lib.job(job["ids"], undo=True)
    lib.run(undo["id"])
    assert all(sha(root / r["path"])==r["hash"] for r in rows)
