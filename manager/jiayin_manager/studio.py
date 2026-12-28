"""Admin-only workbench. Candidate IDs and file state are resolved on the server."""
import os
from functools import lru_cache
import subprocess
import threading
import time
from collections import Counter
import re
from typing import Literal

from fastapi import BackgroundTasks
from pydantic import Field

from .catalog import Catalog, key, norm, number, positions, release_key
from .files import audio_hash, safe_path, sha
from .library import uid
from .models import ApplyRequest, StrictModel, checked_values
from .store import stamp


class Relation(StrictModel):
    group: str
    ids: list[str] = Field(min_length=1, max_length=500)
    kind: Literal["workId", "sharedRecording", "aliases", "credits"]
    names: list[str] = Field(default_factory=list, max_length=25)


class Selection(StrictModel):
    group: str
    candidate: str
    ids: list[str] = Field(min_length=1, max_length=500)
    fields: list[Literal["album_artists", "date", "genres", "language", "track"]]
    preview: str


def compare_album(rows, candidate):
    values = candidate["values"]
    tracks = candidate.get("tracks", [])
    counts = Counter(norm(t["title"]) for t in tracks)
    numbers = Counter((number(t.get("disc")) or 1, number(t.get("track"))) for t in tracks if number(t.get("track")))
    duplicate_numbers = {fid for files in positions(rows).values() if len(files)>1 for fid in files}
    local = Counter(norm(r["metadata"]["title"]) for r in rows)
    lookup = {norm(t["title"]): t for t in tracks}
    result = []
    for r in rows:
        m = r["metadata"]
        title = norm(m["title"])
        hit = lookup.get(title)
        reasons = []
        proposed = {}
        if norm(m["album"]) != norm(values.get("album")):
            reasons.append("专辑名不一致")
        if not hit or not title or local[title] != 1 or counts[title] != 1:
            reasons.append("曲目缺失或重名")
        else:
            duration = hit.get("duration")
            if not isinstance(duration, (int, float)) or duration <= 0 or not r["duration"] or abs(duration-r["duration"]) > 3:
                reasons.append("时长未知或差异超过 3 秒")
            if not m["artists"] or not set(map(norm, m["artists"])).intersection(map(norm, hit.get("artists", []))):
                reasons.append("歌手身份待核实")
            if any(number(m[f]) and number(hit.get(f)) != number(m[f]) for f in ("disc", "track")):
                reasons.append("碟号或曲序不符")
            if r["id"] in duplicate_numbers or numbers[number(hit.get("disc")) or 1, number(hit.get("track"))] > 1:
                reasons.append("碟号与曲序重复")
            if number(hit.get("disc")) > 1 and not m["disc"]:
                reasons.append("多碟归属待核实")
            if m["album_artists"] and set(map(norm, m["album_artists"])) != set(map(norm, values.get("album_artists", []))):
                reasons.append("专辑歌手不同")
            if m["date"] and values.get("date") and not values["date"].startswith(m["date"]):
                reasons.append("发行日期不符")
            if m["album_version"] or m["release_id"] or m["release_track_id"]:
                reasons.append("需验证具体发行版本")
            if not reasons:
                for field in ("album_artists", "date", "genres", "language"):
                    if not m[field] and values.get(field) and field not in r["locks"]:
                        proposed[field] = values[field]
                if not m["track"] and number(hit.get("track")) and "track" not in r["locks"]:
                    proposed["track"] = str(number(hit["track"]))

        if "album_artists" in proposed and (m["album_artist_ids"] or "album_artist_ids" in r["locks"]):
            reasons.append("已有专辑歌手身份需保留")
        if r.get("inspection", {}).get("read_only") or r["path"].lower().endswith((".ape", ".asf", ".wma")):
            reasons.append("此音频格式仅供查看")
        result.append({"id": r["id"], "title": m["title"], "duration": r["duration"], "track": m["track"],
                       "candidate": hit, "reasons": reasons, "values": proposed})
    missing = [t["title"] for t in tracks if norm(t["title"]) not in local]
    partial = len(tracks) != len(rows) or missing or any(v["reasons"] for v in result)
    for item in result:
        item["status"] = "conflict" if item["reasons"] else ("review" if partial else "supported")
        if item["reasons"]:
            item["values"] = {}
    return {"items": result, "missing": missing, "preview": key(candidate["id"], values, tracks,
            [(r["id"], r["hash"], r["locks"]) for r in rows])}


VERSION = "preview.22"


@lru_cache(maxsize=1)
def has_fingerprint():
    try:
        result = subprocess.run([os.getenv("JIAYIN_FFMPEG", "ffmpeg"), "-hide_banner", "-muxers"], timeout=8, capture_output=True)
        return result.returncode == 0 and b"chromaprint" in result.stdout
    except (OSError, subprocess.TimeoutExpired):
        return False


def fingerprint(path):
    result = subprocess.run([os.getenv("JIAYIN_FFMPEG", "ffmpeg"), "-nostdin", "-v", "error",
                             "-threads", "1", "-i", str(path), "-map", "0:a:0", "-t", "120",
                             "-f", "chromaprint", "-"], capture_output=True, check=True, timeout=180)
    if not result.stdout.strip():
        raise ValueError("指纹生成失败")
    return key(result.stdout.hex())


def install_studio(app, store, library, apply):
    catalog = Catalog(store)
    app.state.studio = catalog
    lock = threading.Lock()
    for task in store.all("task"):
        if task["kind"] in ("prepare", "fingerprint") and task["status"] == "running":
            task.update(status="failed", error="上次任务中断，请核对任务记录后重试")
            store.put("task", task["id"], task)

    @app.get("/api/studio")
    def browse(kind: str = "albums", q: str = "", offset: int = 0, ignored: bool = False):
        report, rows, _ = catalog.read()
        hidden = {r["id"] for r in store.all("ignored") if r["ignored"]}
        groups = [g for g in report.get(kind, []) if (g["id"] in hidden) == ignored and
                  norm(q) in norm(g["name"] + " " + g["credit"])]
        page = sorted(groups, key=lambda g: (-len(g["ids"]), g["name"]))[max(offset,0):max(offset,0)+40]
        return {"version": VERSION, "fingerprint_available": has_fingerprint(), "tracks": len(rows), "total": len(groups),
                "counts": {k: sum(g["id"] not in hidden for g in items) for k, items in report.items()},
                "items": [{**{k:v for k,v in g.items() if k != "ids"}, "count": len(g["ids"])} for g in page]}

    def selected(group):
        _, rows, lookup = catalog.read()
        if group not in lookup:
            raise ValueError("分组已更新，请刷新")
        return [rows[i] for i in lookup[group]["ids"]]

    def publish(rows, event):
        revision = store.get("revision", "counter", 0)
        updates = []
        for row in rows:
            if row.get("pending_verification") or row.get("read_error"):
                raise ValueError("请先完成该曲目文件核对再发布整理关系")
            revision += 1
            row.update(published_revision=revision, published_server_id=row["server_id"],
                       published_hash=row["hash"], relation_event=event["id"])
            updates.append(("track", row["id"], row))
        store.put_many(updates + [("revision", "counter", revision), ("relation-event", event["id"], event)])
        return {"id":event["id"], "count":len(rows)}

    @app.post("/api/studio/relations")
    def link(body: Relation):
        with library.operation:
            source = {r["id"]:r for r in selected(body.group)}
            if not set(body.ids) <= source.keys():
                raise ValueError("分组范围已变化")
            rows = [library.track(i) for i in dict.fromkeys(body.ids)]
            for row in rows:
                if (not row.get("server_id") or len(store.bound_tracks(row["server_id"])) != 1
                        or row.get("baseline_server_id",row["server_id"]) != row["server_id"]
                        or row.get("published_hash",row["hash"]) != row["hash"]
                        or sha(safe_path(library.root,row["path"])) != row["hash"]):
                    raise ValueError("请先核对文件及服务器身份")
            if body.kind in ("aliases","credits"):
                value = list(dict.fromkeys(v.strip() for v in body.names if v.strip()))
                if not value or any(len(v)>120 or not v.isprintable() for v in value):
                    raise ValueError("每行填写一条有效资料，最多 120 字")
                if body.kind == "credits" and len(rows) != 1:
                    raise ValueError("参与人员仅限逐首确认")
            else:
                if len(rows)<2:
                    raise ValueError("至少选择两项")
                value = "local:" + uid()
            if body.kind == "sharedRecording":
                tags = {tuple(sorted(re.findall(r"live|remix|instrumental|acoustic|cover|karaoke|伴奏|现场|演唱会|翻唱|ライブ",
                          norm(r["metadata"]["title"])))) for r in rows}
                lengths = [r["duration"] for r in rows]
                recordings = {r["metadata"]["recording_id"] for r in rows} - {""}
                if (len(tags)>1 or len(recordings)>1 or min(lengths)<=0 or max(lengths)-min(lengths)>3
                        or len({norm(r["metadata"]["title"]) for r in rows})!=1
                        or len({tuple(sorted(map(norm,r["metadata"]["artists"]))) for r in rows})!=1):
                    raise ValueError("署名、版本或时长有冲突，只能核对作品关系")
            event = {"id":uid(), "titles":[r["metadata"]["title"] for r in rows], "kind":body.kind, "at":stamp(), "value":value,
                     "before":{r["id"]:[r.get("relationships",{}),r["hash"],r["server_id"]] for r in rows}}
            for row in rows:
                row["relationships"] = {**row.get("relationships",{}),body.kind:value}
            return publish(rows,event)

    @app.get("/api/studio/history")
    def history():
        return list(reversed(store.all("relation-event")))

    @app.post("/api/studio/undo/{event_id}")
    def undo(event_id: str):
        with library.operation:
            event = store.get("relation-event",event_id)
            if not event or event.get("undone"):
                raise ValueError("记录不存在或已撤销")
            rows = []
            for fid,(old,digest,sid) in event["before"].items():
                row = library.track(fid)
                if (row.get("relation_event") != event_id or row.get("server_id") != sid or row["hash"]!=digest
                        or sha(safe_path(library.root,row["path"])) != digest):
                    raise ValueError("已发生后续修改，请重新核对")
                row["relationships"] = old
                rows.append(row)
            event["undone"] = stamp()
            return publish(rows,event)

    @app.get("/api/studio/group/{group}")
    def detail(group: str):
        rows = selected(group)
        slots = positions(rows)
        return {"items": sorted(rows, key=lambda r: (number(r["metadata"]["disc"]) or 1, number(r["metadata"]["track"]))),
                "collisions": [ids for ids in slots.values() if len(ids)>1],
                "single_album": len({release_key(r) for r in rows}) == 1}

    @app.post("/api/studio/group/{group}/ignore")
    def ignore(group: str, ignored: bool):
        selected(group)
        return store.put("ignored", group, {"id":group, "ignored":ignored, "at":stamp()})

    def comparison(group, candidate):
        rows = selected(group)
        if len({release_key(r) for r in rows}) != 1:
            raise ValueError("请从同一张专辑发起核对")
        albums = catalog.read()[0]["albums"]
        full = next((g for g in albums if rows[0]["id"] in g["ids"]), None)
        if not full or set(full["ids"]) != {r["id"] for r in rows}:
            raise ValueError("请从完整专辑发起核对")
        item = store.get("music-candidate", candidate)
        if not item or item["kind"] != "album" or item["source"] not in store.get("config","music-sources",{"enabled":["qq","netease"]})["enabled"]:
            raise ValueError("候选不存在或来源已停用")
        return compare_album(rows, item)

    def album_evidence(candidate, row):
        item = store.get("music-candidate", candidate)
        if (not item or item["kind"] != "album" or item["source"] not in
                store.get("config", "music-sources", {"enabled":["qq","netease"]})["enabled"]):
            raise ValueError("请重新检索专辑候选")
        group = next((g for g in catalog.read()[0]["albums"] if row["id"] in g["ids"]), None)
        if not group:
            return None
        report = compare_album(selected(group["id"]), item)
        pair = next(p for p in report["items"] if p["id"] == row["id"])
        if pair["status"] == "supported" and pair["values"]:
            return {"id":candidate, "file_id":row["id"], "duration":pair["candidate"]["duration"],
                    "values":pair["values"], "source":item["source"]}
        return None

    app.state.album_evidence = album_evidence

    @app.get("/api/studio/compare/{group}/{candidate}")
    def compare(group: str, candidate: str):
        return comparison(group, candidate)

    @app.post("/api/studio/drafts")
    def drafts(body: Selection):
        with library.operation:
            comparison_data = comparison(body.group, body.candidate)
            if comparison_data["preview"] != body.preview:
                raise ValueError("资料已变化，请重新预览")
            indexed = {item["id"]:item for item in comparison_data["items"]}
            patches = {}
            for fid in dict.fromkeys(body.ids):
                item = indexed.get(fid)
                if not item or item["status"] == "conflict":
                    raise ValueError("不能包含冲突或其他分组的文件")
                row = library.track(fid)
                if sha(safe_path(library.root, row["path"])) != row["hash"]:
                    raise ValueError("文件已变化，请重新体检")
                patch = {k:v for k,v in item["values"].items() if k in body.fields}
                if patch:
                    patches[fid] = checked_values(patch)
            if not patches:
                raise ValueError("没有可补充的字段")
            changes = []
            for fid, values in patches.items():
                changes.extend(library.draft([fid], values, True, "album", [body.candidate]))
            return changes

    def run(task, body):
        try:
            if task["kind"] == "prepare":
                job = apply(body)
                task["job"] = job["id"]
                store.put("task", task["id"], task)
                library.run(job["id"])
                task["status"] = store.get("job", job["id"])["status"]
            else:
                for i, fid in enumerate(dict.fromkeys(body.ids)):
                    if store.get("task", task["id"]).get("cancel"):
                        task["status"] = "paused"
                        break
                    row = library.track(fid)
                    if store.get("fingerprint", fid, {}).get("hash") != row["hash"]:
                        path = safe_path(library.root, row["path"])
                        if sha(path) != row["hash"]:
                            raise ValueError("文件已变化，请重新体检")
                        pcm, fp = audio_hash(path), fingerprint(path)
                        if sha(path) != row["hash"]:
                            raise ValueError("计算期间文件已变化")
                        store.put("fingerprint", fid, {"id":fid, "hash":row["hash"], "pcm":pcm, "fingerprint":fp})
                        with catalog.lock:
                            catalog.version = -1
                    task["progress"] = f"{i+1} / {len(body.ids)}"
                    if store.get("task", task["id"]).get("cancel"):
                        task["status"] = "paused"
                        break
                    store.put("task", task["id"], task)
                    time.sleep(0.1)
                else:
                    task["status"] = "completed"
        except Exception as exc:
            task.update(status="failed", error=str(exc) if isinstance(exc, ValueError) else "处理失败，请核对文件与 FFmpeg")
        finally:
            store.put("task", task["id"], task)
            lock.release()

    @app.post("/api/studio/tasks/{kind}")
    def start(kind: Literal["prepare","fingerprint"], body: ApplyRequest, background: BackgroundTasks):
        if kind == "fingerprint" and not has_fingerprint():
            raise ValueError("当前 FFmpeg 不支持 Chromaprint，无法计算指纹")
        if library.worker.locked() or not lock.acquire(False):
            raise ValueError("已有任务正在执行")
        try:
            tid = uid()
            task = store.put("task", tid, {"id":tid, "kind":kind, "status":"running", "at":stamp(),
                                          "files":body.ids if kind=="fingerprint" else []})
            background.add_task(run, task, body)
            return task
        except Exception:
            lock.release()
            raise

    @app.post("/api/studio/resume/{tid}")
    def resume(tid: str, background: BackgroundTasks):
        task = store.get("task", tid)
        if not has_fingerprint():
            raise ValueError("当前 FFmpeg 不支持 Chromaprint")
        if not task or task["kind"] != "fingerprint" or task["status"] not in {"paused","failed"}:
            raise ValueError("任务不可继续")
        body = ApplyRequest(ids=task["files"])
        if not lock.acquire(False):
            raise ValueError("已有任务正在执行")
        try:
            task.update(status="running",cancel=False)
            task.pop("error",None)
            store.put("task",tid,task)
            background.add_task(run,task,body)
            return task
        except Exception:
            lock.release()
            raise

    @app.post("/api/studio/pause/{tid}")
    def pause(tid: str):
        task = store.get("task", tid)
        if not task or task["kind"] != "fingerprint":
            raise ValueError("任务不存在")
        task["cancel"] = True
        return store.put("task", tid, task)
