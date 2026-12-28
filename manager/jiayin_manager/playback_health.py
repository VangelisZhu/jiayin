"""Explicit read-only verification. Never schedule a decoder on app startup."""
import threading
import uuid
import time
from pathlib import Path
from mutagen import MutagenError
from typing import Literal

from fastapi import BackgroundTasks, Request
from pydantic import Field

from .catalog import file_stamp
from .files import audio_hash, safe_path, READ_ONLY
from .models import StrictModel
from .store import stamp


class Incident(StrictModel):
    song: str = Field(min_length=1, max_length=512)
    position: int = Field(ge=0, le=604800000, strict=True)
    category: Literal["network", "decode", "stall", "other"]
    source: Literal["raw", "transcode", "download"]
    action: Literal["retry", "fallback", "end", "stop"]


def install(app, library, service):
    store = library.store
    gate = threading.Lock()
    stop = threading.Event()
    state_key = "audio-audit"

    def progress(**fields):
        return store.put("audio-status", state_key, fields)

    def status():
        return store.get("audio-status", state_key, {"state": "idle"})

    if status()["state"] == "running":
        progress(state="interrupted", at=stamp())

    def verify(row, force):
        key = row["id"]
        result = {"hash": row["hash"], "state": "unchecked"}
        try:
            path = safe_path(library.root, row["path"])
            before = file_stamp(path)[0]
            cached = store.get("audio-result", key, {})
            if not before or before != (row.get("stamp") or [None])[0]:
                result["state"] = "changed"
            elif (not force and cached.get("hash") == row["hash"] and cached.get("stamp") == before
                  and cached.get("state") in ("ok", "invalid")):
                return cached["state"]
            else:
                result["stamp"] = before
                try:
                    audio_hash(path)
                    result["state"] = "ok"
                except ValueError as exc:
                    result["state"] = "timeout" if "超时" in str(exc) else "invalid"
                if before != file_stamp(path)[0]:
                    result["state"] = "changed"
        except MutagenError:
            result["state"] = "invalid"
        except Exception:
            # A missing mount or executable must not be described as corrupted music.
            result["state"] = "unchecked"
        result["at"] = stamp()
        store.put("audio-result", key, result)
        return result["state"]

    def run(file_id, force):
        done = problems = 0
        try:
            rows = [library.track(file_id)] if file_id else [
                r for r in store.all("track") if not r.get("missing") and not r.get("read_error")]
            total = len(rows)
            for row in rows:
                if stop.is_set():
                    break
                if done % 10 == 0:
                    progress(state="running", total=total, done=done, problems=problems)
                if verify(row, force) != "ok":
                    problems += 1
                done += 1
                time.sleep(.01)
            progress(state="completed" if done == total else "paused", done=done,
                     total=total, problems=problems, at=stamp())
        except Exception:
            progress(state="failed", done=done, at=stamp())
        finally:
            gate.release()

    @app.post("/api/audio-health")
    def start(background: BackgroundTasks, file_id: str = "", force: bool = False):
        if file_id:
            library.track(file_id)
        if library.worker.locked() or not gate.acquire(blocking=False):
            raise ValueError("已有文件任务进行中，请稍后再试")
        try:
            stop.clear()
            task = progress(state="running", done=0)
            background.add_task(run, file_id, force or bool(file_id))
            return task
        except Exception:
            gate.release()
            raise

    @app.get("/api/audio-health/status")
    def current():
        return status()

    @app.post("/api/audio-health/pause")
    def pause():
        stop.set()
        return {"ok": True}

    @app.post("/api/member/playback-issues")
    def submit(body: Incident, request: Request):
        actor = service.actor(request)
        service.writable(actor)
        row = service.row(body.song, actor)
        # No personal names, device IDs, URLs, request messages or client paths.
        # The latest report per file replaces older reports; re-submission is bounded.
        store.put("audio-incident", row["id"], {**body.model_dump(), "at": stamp(), "hash": row["hash"],
                                              "revision": uuid.uuid4().hex})
        return {"ok": True}

    @app.post("/api/audio-health/resolve")
    def resolve(file_id: str, revision: str):
        with store.transaction():
            item = store.get("audio-incident", file_id)
            if not item or item["revision"] != revision:
                raise ValueError("记录已变化，请刷新后再处理")
            store.delete("audio-incident", file_id)
        return {"ok": True}

    @app.get("/api/audio-health")
    def report():
        results = store.keyed("audio-result")
        reports = store.keyed("audio-incident")
        issues = []
        checked = total = 0
        labels = {"decode": "解码异常", "network": "网络中断", "stall": "持续缓冲", "other": "播放失败",
                  "raw": "原始流", "transcode": "转码", "download": "下载",
                  "end": "末尾保护", "retry": "尝试重连", "fallback": "尝试转码", "stop": "停止"}
        for row in store.all("track"):
            if row.get("missing") or row.get("read_error"):
                continue
            total += 1
            key = row["id"]
            path = row["path"]
            def issue(kind, detail, **extra):
                issues.append(dict(kind=kind, id=key, path=path, detail=detail, **extra))
            if Path(path).suffix.lower() in READ_ONLY:
                issue("compat", "原始格式可能不受支持，家音 preview.22 优先请求 MP3 转码")
            check = results.get(key)
            if check and check.get("hash") == row.get("hash"):
                outcome = check["state"]
                if check.get("stamp") and check["stamp"] != (row.get("stamp") or [None])[0]:
                    outcome = "changed"
                if outcome in ("ok", "invalid"):
                    checked += 1
                if outcome == "invalid":
                    issue("integrity", "未通过解码或完整性校验，请核对原件与备份")
                elif outcome != "ok":
                    issue("unknown", {"changed": "文件变化，请更新索引后再查", "timeout": "解码超时，请单独复查"}.get(outcome, "无法检查，请核对挂载、权限和解码器"))
            event = reports.get(key)
            if event:
                detail = " · ".join([labels[event["source"]], labels[event["category"]],
                                     str(event["position"] // 1000) + " 秒", labels[event["action"]]])
                if event.get("hash") != row.get("hash"):
                    detail += " · 上报后文件已变化"
                issue("incident", detail, at=event["at"], revision=event["revision"])
        return dict(task=status(), checked=checked, total=total, issues=issues)
