import json
import os
import shutil
import threading
import time
import uuid
from copy import deepcopy
from collections import Counter, defaultdict
from pathlib import Path

from mutagen import MutagenError

from .media_check import classify, FormatMismatch
from .files import READ_ONLY, EXTENSIONS, audio_hash, broken, read_metadata, safe_path, sha, target_path, write_metadata, write_artwork
from .models import checked_values
from .store import stamp
from .catalog import file_stamp, inspect_file, release_key
from .files import check_lyric_owner, sidecars


def uid():
    return uuid.uuid4().hex


class PlaybackWait(Exception):
    pass


class LibraryManager:
    def __init__(self, root: Path, store):
        self.root = root.resolve(strict=True)
        self.store = store
        if store.path.is_relative_to(self.root) or self.root.is_relative_to(store.path):
            raise ValueError("音乐与后台数据目录必须独立")
        self.operation = threading.RLock()
        self.worker = threading.Lock()
        self.playback_gate = threading.RLock()
        # A legacy draft without an application cannot be attributed safely.
        for draft in store.documents("change", "json_extract(body,'$.status')='draft'"):
            if not draft.get("correction_id") and not draft.get("origin_version"):
                store.put("change", draft["id"], {**draft, "status": "legacy_review"})
        self._findings_lock = threading.Lock()
        self._findings_cache = None
        self._findings_revision = -1
        self._findings_expires = 0
        # Interrupted operations remain paused until explicitly resumed. Reconcile journal first.
        for job in store.all("job"):
            if job["status"] not in {"running", "queued", "waiting_playback"}:
                continue
            # A crash can occur after file+change commit but before job progress.
            for cid in job["ids"]:
                c = store.get("change", cid, {})
                version = c.get("file_version")
                if version and c.get("status") == ("undone" if job["undo"] else "applied"):
                    row = store.get("track", c["file_id"], {})
                    if all(row.get(k) == v for k, v in version.items()):
                        job.setdefault("versions", {})[c["file_id"]] = version
                        job["results"][cid] = {"ok": True}
            done = all(job["results"].get(cid, {}).get("ok") for cid in job["ids"])
            job.update(status="awaiting_scan" if done else "paused",
                       stage="等待扫描与核对" if done else "服务重启，已暂停")
            store.put("job", job["id"], job)

    def track(self, file_id):
        row = self.store.get("track", file_id)
        if not row or row.get("missing"):
            raise ValueError("曲目不存在或文件已丢失，请重新体检")
        if row.get("read_error"):
            raise ValueError("文件暂时不可读，请恢复挂载后重新体检")
        return row

    def occupied(self, changes):
        ids = {self.track(c["file_id"]).get("server_id") for c in changes} - {None, ""}
        return sum(lease["expires"] > stamp() and bool(ids.intersection(lease["ids"]))
                   for lease in self.store.all("playback-lease"))

    def check_idle(self, changes):
        if self.occupied(changes):
            raise PlaybackWait()

    def _read_entry(self, relative, old, full):
        path = safe_path(self.root, relative)
        signature = file_stamp(path)
        unchanged = (not full and old.get("stamp") == signature
                     and not old.get("read_error") and not old.get("missing"))
        # Reclassify possible videos once even on upgrade from older indexes.
        if unchanged and (old.get("media_checked") or path.suffix.lower() not in {".m4a", ".mp4", ".asf", ".wma"}):
            return old
        if classify(path) == "video":
            if signature != file_stamp(path):
                raise ValueError("扫描期间文件变化")
            return None
        metadata, duration = read_metadata(path)
        inspection = inspect_file(path)
        file_hash = sha(path)
        if signature != file_stamp(path):
            raise ValueError("扫描期间文件变化")
        return {**old, "stamp": signature, "inspection": inspection, "id": old.get("id") or uid(),
                "path": relative, "metadata": metadata, "duration": duration, "hash": file_hash,
                "size": signature[0][0], "media_checked": True, "missing": False, "read_error": "",
                "scan_verified": old.get("scan_verified", False) and old.get("hash") == file_hash,
                "scanned_at": stamp(), "locks": old.get("locks", [])}

    def _scan_entry(self, relative, old, full, errors, videos):
        try:
            row = self._read_entry(relative, old, full)
        except (ValueError, OSError, UnicodeError, MutagenError, EOFError) as exc:
            issue = {"path": relative, "error": type(exc).__name__}
            if isinstance(exc, FormatMismatch):
                issue["reason"] = str(exc)
            errors.append(issue)
            if old and not old.get("missing"):
                self.store.put("track", old["id"], {**old, "read_error": issue["error"]})
            return False
        if row is None:
            videos.append(relative)
            if old and not old.get("video"):
                self.store.put("track", old["id"], {**old, "missing": True, "video": True, "read_error": ""})
            return False
        if row is not old:
            row.pop("video", None)
            self.store.put("track", row["id"], row)
        return True

    def rescan_one(self, relative):
        if not relative or any(not part or part.startswith(".") for part in relative.split("/")) or (
                "\\" in relative or Path(relative).suffix.lower() not in EXTENSIONS):
            raise ValueError("请从曲库中选择有效文件")
        with self.operation:
            prior = self.store.documents("track", "json_extract(body,'$.path')=?", (relative,))
            scan = self.store.get("scan", "latest", {})
            videos = list(scan.get("videos", []))
            errors = list(scan.get("errors", []))
            if len(prior) > 1 or not (prior or relative in videos or any(e["path"] == relative for e in errors)):
                raise ValueError("文件未登记或路径重复，请重新体检")
            safe_path(self.root, relative)
            errors = [e for e in errors if e["path"] != relative]
            videos = [p for p in videos if p != relative]
            with self.store.transaction():
                ok = self._scan_entry(relative, prior[0] if prior else {}, True, errors, videos)
                count = self.store.db.execute(
                    "SELECT count(*) FROM documents WHERE kind='track' AND NOT coalesce(json_extract(body,'$.missing'),0)"
                ).fetchone()[0]
                self.store.put("scan", "latest", {**scan, "rechecked_at": stamp(), "count": count,
                                                  "errors": errors, "videos": videos})
            return {"status": "audio" if ok else "video" if relative in videos else "error"}

    def scan(self, progress=None, full=False):
        with self.operation:
            prior = {r["path"]: r for r in self.store.all("track")}
            seen, errors, videos, unreadable = set(), [], [], []
            count = 0
            for folder, dirs, files in os.walk(self.root, followlinks=False, onerror=unreadable.append):
                dirs[:] = [d for d in dirs if not d.startswith(".") and not (Path(folder) / d).is_symlink()]
                for name in files:
                    if name.startswith(".") or Path(name).suffix.lower() not in EXTENSIONS:
                        continue
                    relative = (Path(folder) / name).relative_to(self.root).as_posix()
                    seen.add(relative)
                    if self._scan_entry(relative, prior.get(relative, {}), full, errors, videos):
                        count += 1
                    if progress and len(seen) % 10 == 0:
                        progress(count, len(errors))
            uncertain = bool(unreadable or (prior and not count and not videos))
            if uncertain:
                errors.append({"path": "", "error": "目录不可达或空挂载，保留原曲库"})
                last = self.store.get("scan", "latest", {})
                videos.extend(p for p in last.get("videos", []) if p not in seen)
                errors.extend(e for e in last.get("errors", []) if e["path"] and e["path"] not in seen)
            for relative, row in prior.items():
                if relative not in seen and not row.get("missing"):
                    if uncertain:
                        row["read_error"] = "目录暂时不可读"
                    else:
                        row["missing"] = True
                    self.store.put("track", row["id"], row)
            result = {"count": count, "errors": errors, "videos": sorted(videos)}
            self.store.put("scan", "latest", {"at": stamp(), **result})
            return result

    def findings(self, refresh=False):
        # Only one request may inspect sidecars. Page navigation must not launch
        # thousands of filesystem reads again, or stack concurrent scans on NAS.
        with self._findings_lock:
            revision = self.store.track_revision()
            if (not refresh and self._findings_cache is not None
                    and revision == self._findings_revision
                    and time.monotonic() < self._findings_expires):
                return deepcopy(self._findings_cache)
            result = self._inspect_findings()
            if revision == self.store.track_revision():
                self._findings_cache = result
                self._findings_revision = revision
                self._findings_expires = time.monotonic() + 300
            return deepcopy(result)

    def _inspect_findings(self):
        findings, albums = [], defaultdict(list)
        for row in self.store.all("track"):
            if row.get("video"):
                continue
            if row.get("read_error"):
                findings.append({"file_id": row["id"], "kind": "unreadable", "detail": "暂时无法读取，恢复后请重新体检"})
                continue
            if row.get("missing"):
                findings.append({"file_id": row["id"], "kind": "missing_file", "detail": "原文件不存在，等待核对身份"})
                continue
            m = row["metadata"]
            kinds = []
            for field in ("date", "track"):
                if not m[field]:
                    kinds.append(("missing_" + field, "缺少发行日期" if field == "date" else "缺少曲序"))
            if any(broken(str(v)) for v in m.values()):
                kinds.append(("encoding", "标签包含替换符或非法控制字符"))
            for field, label in [("title", "歌名"), ("artists", "歌曲歌手"), ("album", "专辑"), ("album_artists", "专辑歌手"), ("genres", "曲风"), ("region", "整理地区"), ("language", "语种")]:
                if not m[field]:
                    kinds.append(("missing_" + field, f"缺少{label}"))
            if len(m["artists"]) == 1 and any(s in m["artists"][0].lower() for s in (" feat. ", " ft. ", " / ", "; ")):
                kinds.append(("collaboration", "署名可能含多位演唱者，需要核实，不能按符号直接拆分"))
            if row.get("scan_verified") and m["album_artists"] and m["album"] and m["track"]:
                try:
                    if row["path"] != target_path(row):
                        kinds.append(("directory", "实际路径与已确认标签建议路径不同"))
                except ValueError:
                    pass
            lrc = safe_path(self.root, row["path"], False).with_suffix(".lrc")
            if lrc.exists():
                safe_path(self.root, lrc.relative_to(self.root).as_posix())
                try:
                    text = lrc.read_text("utf-8-sig")
                    if broken(text):
                        kinds.append(("lyrics_encoding", "歌词文本已损坏，需恢复或匹配候选"))
                except UnicodeError:
                    kinds.append(("lyrics_encoding", "歌词不是有效 UTF-8，需预览解码候选"))
            for kind, detail in kinds:
                findings.append({"file_id": row["id"], "kind": kind, "detail": detail})
            if m["album"]:
                albums[m["album"].strip().casefold()].append(row)
        for group in albums.values():
            signatures = {(tuple(r["metadata"]["album_artists"]), r["metadata"]["release_id"], r["metadata"]["album_version"]) for r in group}
            if len(signatures) > 1:
                for r in group:
                    findings.append({"file_id": r["id"], "kind": "album_review", "detail": "同名专辑存在不同署名或发行版本：可能合理，需核对，不自动合并"})
        return findings

    def draft(self, ids, values, lock=True, source="manual", evidence=None):
        if any(self.track(i)["path"].lower().endswith(READ_ONLY) for i in ids):
            raise ValueError("APE 和 WMA 当前仅供查看")
        values = dict(values)
        if "artists" in values:
            values.setdefault("artist_credit", " / ".join(values["artists"]))
            values.setdefault("artist_ids", [])
        if "album_artists" in values:
            values.setdefault("album_artist_ids", [])
        values = checked_values(values)
        changes = []
        for file_id in dict.fromkeys(ids):
            row = self.track(file_id)
            if source != "manual" and set(values) & set(row["locks"]):
                raise ValueError("关联字段已被人工锁定，请重新检查建议")
            allowed = {k: v for k, v in values.items() if source == "manual" or k not in row["locks"]}
            if any(k in allowed and allowed[k] != row["metadata"][k] for k in ("album", "album_artists", "album_version", "date")):
                if source != "manual" and {"release_id", "release_track_id"} & set(row["locks"]):
                    raise ValueError("关联发行身份已被人工锁定，请先核对")
                for identity in ("release_id", "release_track_id"):
                    allowed.setdefault(identity, "")
            diff = {k: v for k, v in allowed.items() if row["metadata"][k] != v}
            if not diff:
                continue
            change = {"id": uid(), "file_id": file_id, "kind": "tags", "path": row["path"],
                      "before_hash": row["hash"], "before": {k: row["metadata"][k] for k in diff},
                      "values": diff, "lock": lock, "source": source, "evidence": evidence or [],
                      "origin_version": 20, "status": "draft", "at": stamp()}
            self.store.put("change", change["id"], change)
            changes.append(change)
        return changes

    def move_draft(self, ids):
        changes, destinations = [], set()
        for file_id in dict.fromkeys(ids):
            row = self.track(file_id)
            if row["path"].lower().endswith(READ_ONLY):
                raise ValueError("APE 和 WMA 当前仅供查看")
            if not row.get("scan_verified"):
                raise ValueError("请先完成此曲目的服务器扫描与身份核对，再生成目录迁移")
            destination = target_path(row)
            if destination == row["path"]:
                continue
            path = safe_path(self.root, destination, must_exist=False)
            if path.exists() or destination.casefold() in destinations:
                raise ValueError("目标路径重名，请修正版本标识；不会覆盖")
            destinations.add(destination.casefold())
            change = {"id": uid(), "file_id": file_id, "kind": "move", "path": row["path"], "destination": destination,
                      "before_hash": row["hash"], "before": {"path": row["path"]}, "values": {"path": destination},
                      "lock": False, "source": "directory", "evidence": [], "origin_version": 20, "status": "draft", "at": stamp()}
            self.store.put("change", change["id"], change)
            changes.append(change)
        return changes

    def artwork_draft(self, file_id, asset):
        row = self.track(file_id)
        if row["path"].lower().endswith(READ_ONLY):
            raise ValueError("APE 和 WMA 当前仅供查看")
        change = {"id": uid(), "file_id": file_id, "kind": "artwork", "path": row["path"],
                  "before_hash": row["hash"], "before": {"cover": "当前内嵌封面"}, "values": {},
                  "artwork": asset, "lock": False, "source": "manual", "evidence": [], "origin_version": 20, "status": "draft", "at": stamp()}
        self.store.put("change", change["id"], change)
        return change

    def lyric_draft(self, file_id, text, origin, translation=False):
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > 1024 * 1024 or broken(text):
            raise ValueError("歌词为空、过长或仍含损坏字符")
        row = self.track(file_id)
        if row["path"].lower().endswith(READ_ONLY):
            raise ValueError("APE 和 WMA 当前仅供查看")
        audio = safe_path(self.root, row["path"])
        path = audio.with_suffix(".zh.lrc" if translation else ".lrc")
        safe_path(self.root, path.relative_to(self.root).as_posix(), False)
        check_lyric_owner(audio, path)
        if path.exists() and path.stat().st_size > 1024 * 1024:
            raise ValueError("原歌词文件过大，请单独检查")
        change = {"id": uid(), "file_id": file_id, "kind": "lyrics", "path": path.relative_to(self.root).as_posix(),
                  "before_hash": sha(path) if path.exists() else None, "audio_hash": row["hash"],
                  "before": {"lyrics": path.read_bytes().decode("utf-8", "replace") if path.exists() else ""},
                  "values": {"lyrics": text}, "translation": translation, "lock": False, "source": origin, "evidence": [], "origin_version": 20, "status": "draft", "at": stamp()}
        self.store.put("change", change["id"], change)
        return change

    def job(self, ids, undo=False, correction_id=None):
        with self.operation, self.store.transaction():
            changes = [self.store.get("change", i) for i in dict.fromkeys(ids)]
            if not changes or any(c is None for c in changes):
                raise ValueError("修改草稿不存在")
            if not undo and any(c.get("correction_id") != correction_id for c in changes):
                raise ValueError("资料纠正只能由已批准的申请执行")
            if correction_id:
                parent = self.store.get("correction", correction_id, {})
                if parent.get("status") != "executing" or list(ids) != parent.get("accepted_ids", parent.get("ids")):
                    raise ValueError("申请与执行选择不一致")
            if len({c["kind"] == "move" for c in changes}) > 1:
                raise ValueError("标签与目录迁移必须分批执行")
            if len({(c["file_id"], c["kind"], c.get("translation", False)) for c in changes}) != len(changes):
                raise ValueError("同一曲目有重叠修改，请先选择一个草稿")
            if any((c["status"] not in {"applied", "queued"} or not c.get("effects")) if undo else c["status"] != "draft" for c in changes):
                raise ValueError("草稿已执行或正在其他任务中")
            selected = {c["id"] for c in changes}
            files = {c["file_id"] for c in changes}
            queued = self.store.documents("change", "json_extract(body,'$.status') IN ('queued','undo_queued')")
            if any(c["id"] not in selected and c["file_id"] in files for c in queued):
                raise ValueError("同一文件已有未完成任务，请先继续或回退原任务")
            job = {"id": uid(), "ids": [c["id"] for c in changes], "undo": undo, "status": "paused", "results": {}, "at": stamp()}
            if not undo:
                for c in changes:
                    current = self.track(c["file_id"])
                    if "bound_id" in c and current.get("server_id") != c["bound_id"]:
                        raise ValueError("歌曲绑定已变化，请重新预览")
                    c["bound_id"] = current.get("server_id")
            if correction_id:
                job["correction_id"] = correction_id
            for c in changes:
                c["status"] = "undo_queued" if undo else "queued"
                self.store.put("change", c["id"], c)
            return self.store.put("job", job["id"], job)

    def run(self, job_id):
        if not self.worker.acquire(blocking=False):
            with self.store.transaction():
                job = self.store.get("job", job_id)
                if job and job["status"] in {"paused", "failed", "waiting_playback"}:
                    self.store.put("job", job_id, {**job, "status": "queued", "stage": "等待前一个文件任务完成"})
            return
        try:
            job = self.store.get("job", job_id)
            if not job or job["status"] not in {"paused", "failed", "waiting_playback", "queued"}:
                raise ValueError("任务不可继续")
            remaining = [self.store.get("change", cid) for cid in job["ids"]
                         if not job["results"].get(cid, {}).get("ok")]
            if job["status"] == "waiting_playback":
                try:
                    if self.occupied(remaining):
                        return
                except ValueError:
                    pass  # Resolve unreadable tracks to per-entry errors in the write loop.
            job.update(status="running", updated=stamp(), stage="核对文件与播放状态")
            job.setdefault("started", stamp())
            self.store.put("job", job_id, job)
            for change_id in job["ids"]:
                if self.store.get("job", job_id)["status"] == "paused":
                    return
                if job["results"].get(change_id, {}).get("ok"):
                    continue
                try:
                    with self.operation:
                        change = self.store.get("change", change_id)
                        self.check_idle(remaining if change["kind"] == "move" else [change])
                        if "bound_id" in change and change["bound_id"] != self.track(change["file_id"]).get("server_id"):
                            raise ValueError("歌曲绑定已变化，请人工核对")
                        if change["status"] not in ({"undo_queued","undone"} if job["undo"] else {"queued","rejected","applied"}):
                            raise ValueError("修改已被其他任务接管，停止重复执行")
                        if change.get("correction_id") and not job["undo"]:
                            self.correction_guard(change)
                        if change["kind"] == "lyrics":
                            # Earlier approved tag/cover writes in this exact job may change
                            # the container hash; only accept their journalled final hash.
                            for previous_id, result in job["results"].items():
                                previous = self.store.get("change", previous_id)
                                if result.get("ok") and previous["file_id"] == change["file_id"] and previous["kind"] in {"tags", "artwork"} and previous["before_hash"] == change["audio_hash"]:
                                    change["audio_hash"] = previous["effects"][0]["after"]
                        if change["status"] == "rejected":
                            job["results"][change_id] = {"ok": True, "skipped": True}
                            self.store.put("job", job_id, job)
                            continue
                        with self.store.transaction():
                            if self.store.get("job",job_id)["status"] == "paused":
                                return
                            job.update(stage="备份、回退与校验" if job["undo"] else "备份与校验音频", updated=stamp())
                            self.store.put("job", job_id, job)
                        self._undo(change) if job["undo"] else self._apply(change)
                        job.setdefault("versions", {})[change["file_id"]] = change["file_version"]
                    job["results"][change_id] = {"ok": True}
                except PlaybackWait:
                    job["results"].pop(change_id, None)
                    with self.store.transaction():
                        if self.store.get("job", job_id)["status"] == "paused":
                            return
                        job.update(status="waiting_playback", stage="等待播放结束，设备释放后继续", updated=stamp())
                        self.store.put("job", job_id, job)
                    return
                except Exception as exc:
                    # Never include network URLs, credentials, absolute paths or arbitrary provider bodies.
                    job["results"][change_id] = {"ok": False, "error": str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
                with self.store.transaction():
                    live = self.store.get("job", job_id)
                    job.update(status=live["status"], stage=live.get("stage", ""), updated=stamp())
                    self.store.put("job", job_id, job)
                    if job["status"] == "paused":
                        return
            with self.store.transaction():
                if self.store.get("job",job_id)["status"] == "paused":
                    return
                job["status"] = "awaiting_scan" if all(r["ok"] for r in job["results"].values()) else "failed"
                job["stage"] = "等待服务器扫描与核对" if job["status"] == "awaiting_scan" else "执行失败，请检查失败项"
                self.store.put("job", job_id, job)
        finally:
            self.worker.release()

    def pause(self, job_id):
        with self.store.transaction():
            job = self.store.get("job", job_id)
            if not job or job["status"] not in {"running","waiting_playback","queued"}:
                raise ValueError("任务当前未运行")
            was_running = job["status"] == "running"
            job.update(status="paused", stage="管理员已暂停")
            self.store.put("job", job_id, job)
            if job.get("correction_id") and not was_running:
                parent = self.store.get("correction", job["correction_id"])
                parent.update(status="paused", stage=job["stage"])
                self.store.put("correction", parent["id"], parent)
            return job

    def _stage_effect(self, change, path, content=None, move_to=None):
        relative = path.relative_to(self.root).as_posix()
        safe_path(self.root, relative, False)
        before = sha(path) if path.exists() else None
        backup = self.store.path / "backups" / change["id"] / str(len(change.get("effects", [])))
        backup.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if shutil.disk_usage(backup.parent).free < path.stat().st_size + 8 * 1024 * 1024:
                raise ValueError("备份空间不足")
            shutil.copy2(path, backup)
            if sha(backup) != before:
                raise ValueError("备份验证失败")
        return {"path": relative, "destination": move_to, "before": before, "after": None,
                "backup": backup.relative_to(self.store.path).as_posix(), "done": False}

    def refresh_inspection(self, row):
        path = safe_path(self.root, row["path"])
        try:
            row["inspection"] = inspect_file(path)
            row["stamp"] = file_stamp(path)
        except (OSError, ValueError, MutagenError, EOFError):
            row.pop("stamp", None)
            row.pop("inspection", None)

    def _apply(self, change):
        row = self.track(change["file_id"])
        if change["kind"] == "lyrics":
            self._check_lyric_target(change, row)
        if row["path"].lower().endswith(READ_ONLY):
            raise ValueError("APE 和 WMA 当前仅供查看")
        if change.get("effects"):
            self._recover(change)
            return
        path = safe_path(self.root, change["path"], False)
        if (sha(path) if path.exists() else None) != change["before_hash"]:
            raise ValueError("文件在预览后已变化，请重新分析")
        if change["kind"] == "lyrics" and sha(safe_path(self.root, row["path"])) != change["audio_hash"]:
            raise ValueError("歌曲在歌词预览后已变化")
        effects = []
        change["old_locks"] = row["locks"]
        if change["kind"] == "move":
            if not row.get("scan_verified"):
                raise ValueError("当前标签尚未完成服务器扫描核对")
            target = safe_path(self.root, change["destination"], False)
            if target.exists():
                raise ValueError("目标已存在，不会覆盖")
            self._move_owners(change)
            effects.append(self._stage_effect(change, path, move_to=change["destination"]))
            # Lyrics move with their track; shared artwork is copied and retained at source.
            for sidecar in sidecars(path):
                check_lyric_owner(path, sidecar)
                destination = target.with_name(target.stem + sidecar.name[len(path.stem):])
                check_lyric_owner(target, destination)
                if destination.exists():
                    raise ValueError("歌词目标重名")
                change["effects"] = effects
                effects.append(self._stage_effect(change, sidecar, move_to=destination.relative_to(self.root).as_posix()))
            for name in ("cover.jpg", "cover.png", "folder.jpg"):
                image = path.parent / name
                dest = target.parent / name
                if image.is_file() and not dest.exists():
                    if image.stat().st_size > 16 * 1024 * 1024:
                        raise ValueError("共用封面过大，请先单独整理")
                    safe_path(self.root, image.relative_to(self.root).as_posix())
                    change["effects"] = effects
                    effect = self._stage_effect(change, dest, content=image.read_bytes())
                    effect["new_content"] = image.read_bytes().hex()
                    effect["after"] = sha(image)
                    effects.append(effect)
            # Preserve UTF-8 relative-path M3U references. Other encodings require manual review.
            for playlist in self.root.rglob("*.m3u*"):
                if playlist.suffix.lower() not in {".m3u", ".m3u8"}:
                    continue
                safe_path(self.root, playlist.relative_to(self.root).as_posix())
                raw = playlist.read_bytes()
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeError:
                    raise ValueError("存在非 UTF-8 播放列表，请先规范编码再迁移目录")
                lines, altered = [], False
                for line in text.splitlines(keepends=True):
                    value = line.strip()
                    candidate = (playlist.parent / value.replace("\\", "/")).resolve()
                    if value and not value.startswith("#") and candidate == path:
                        newline = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
                        line = os.path.relpath(target, playlist.parent).replace("\\", "/") + newline
                        altered = True
                    lines.append(line)
                if altered:
                    change["effects"] = effects
                    effect = self._stage_effect(change, playlist)
                    effect["new_content"] = "".join(lines).encode().hex()
                    effect["after"] = __import__("hashlib").sha256(bytes.fromhex(effect["new_content"])).hexdigest()
                    effects.append(effect)
        else:
            effects.append(self._stage_effect(change, path))
            temporary = path.parent / (".jiayin-" + change["id"] + path.suffix)
            if path.exists() and shutil.disk_usage(path.parent).free < path.stat().st_size + 8 * 1024 * 1024:
                raise ValueError("音乐目录暂存空间不足")
            try:
                if change["kind"] in {"tags", "artwork"}:
                    try:
                        before_audio = audio_hash(path)
                    except ValueError as exc:
                        raise ValueError("原音频解码校验失败，已停止本次写入；请检查或更换音源后重试") from exc
                    shutil.copy2(path, temporary)
                    if change["kind"] == "tags":
                        write_metadata(temporary, change["values"])
                    if change.get("artwork"):
                        asset = change["artwork"]
                        if not __import__("re").fullmatch(r"[a-f0-9]{64}", asset):
                            raise ValueError("封面标识无效")
                        cover = self.store.path / "artwork" / (asset + ".jpg")
                        if not cover.is_file() or sha(cover) != asset:
                            raise ValueError("封面暂存缺失或校验失败")
                        write_artwork(temporary, cover.read_bytes())
                    try:
                        after_audio = audio_hash(temporary)
                    except ValueError as exc:
                        raise ValueError("暂存音频解码校验失败，已阻止替换原文件") from exc
                    if after_audio != before_audio:
                        raise ValueError("标签修改影响了音频，已阻止写入")
                    actual, _ = read_metadata(temporary)
                    if any(actual[k] != v for k, v in change["values"].items()):
                        raise ValueError("标签回读与预览不一致，已阻止写入")
                else:
                    temporary.write_bytes(change["values"]["lyrics"].encode("utf-8"))
                effects[0]["after"] = sha(temporary)
                effects[0]["stage"] = temporary.relative_to(self.root).as_posix()
                change["effects"] = effects
                self.store.put("change", change["id"], change)
                self._recover(change)
                return
            finally:
                # Keep a persisted stage on failure so an interrupted job can resume.
                if temporary.exists() and not self.store.get("change", change["id"], {}).get("effects"):
                    temporary.unlink()
        for e in effects:
            if e["destination"]:
                e["after"] = e["before"]
        change["effects"] = effects
        self.store.put("change", change["id"], change)
        self._recover(change)

    def _move_owners(self, change):
        source, target = [safe_path(self.root, change[key], False) for key in ("path", "destination")]
        paths = {p.name[len(source.stem):] for p in sidecars(source)} if source.parent.is_dir() else set()
        recorded = {Path(e["path"]).name[len(source.stem):] for e in change.get("effects", [])
                    if e.get("destination") and e["path"].lower().endswith(".lrc")}
        dest_paths = {p.name[len(target.stem):] for p in sidecars(target)} if target.parent.is_dir() else set()
        if change.get("effects"):
            if (paths | dest_paths) != recorded:
                raise ValueError("关联歌词已变化，请人工核对")
        elif dest_paths:
            raise ValueError("歌词目标重名或已有其他版本")
        for suffix in paths | recorded:
            for audio in (source, target):
                check_lyric_owner(audio, audio.with_name(audio.stem + suffix))

    def _finish(self, change, row, undo):
        token = ("undo:" if undo else "apply:") + change["id"]
        row.update(file_version=token, scan_verified=False, pending_verification=True)
        change.update(status="undone" if undo else "applied",
                      file_version={k: row.get(k) for k in ("file_version", "hash", "server_id", "path")})
        with self.store.transaction():
            self.store.put("track", row["id"], row)
            self.store.put("change", change["id"], change)

    def _preflight(self, change, undo):
        self.check_idle([change])
        if change.get("correction_id") and not undo:
            self.correction_guard(change)
        if change["kind"] == "move":
            self._move_owners(change)
        elif change["kind"] == "lyrics":
            self._check_lyric_target(change, self.track(change["file_id"]))

    def _recover(self, change):
        self._preflight(change, False)
        if change["kind"] == "lyrics":
            audio = safe_path(self.root, self.track(change["file_id"])["path"])
            if sha(audio) != change["audio_hash"]:
                raise ValueError("歌曲在歌词暂存后已变化，请重新预览")
        for effect in change["effects"]:
            source = safe_path(self.root, effect["path"], False)
            target = safe_path(self.root, effect["destination"], False) if effect["destination"] else source
            current = sha(target) if target.exists() else None
            if current == effect["after"] and (source == target or not source.exists()):
                effect["done"] = True
            elif source != target and current == effect["after"] and source.exists() and sha(source) == effect["before"]:
                # Recover a crash after the no-overwrite hardlink but before unlink/journal.
                with self.playback_gate:
                    self._preflight(change, False)
                    source.unlink()
                effect["done"] = True
            elif effect["done"]:
                raise ValueError("任务中断后文件又被修改，请人工核对")
            else:
                if (sha(source) if source.exists() else None) != effect["before"]:
                    raise ValueError("执行时文件发生变化，停止当前项")
                target.parent.mkdir(parents=True, exist_ok=True)
                safe_path(self.root, target.relative_to(self.root).as_posix(), False)
                if source != target:
                    if target.exists():
                        raise ValueError("迁移目标已存在")
                    # link+unlink refuses overwrite; mounted library must support hardlinks.
                    with self.playback_gate:
                        self._preflight(change, False)
                        os.link(source, target)
                        source.unlink()
                else:
                    stage = safe_path(self.root, effect["stage"], False) if effect.get("stage") else source.parent / (".jiayin-" + uid() + source.suffix)
                    if not effect.get("stage"):
                        stage.write_bytes(bytes.fromhex(effect["new_content"]))
                    if sha(stage) != effect["after"]:
                        raise ValueError("暂存文件验证失败")
                    with self.playback_gate:
                        self._preflight(change, False)
                        os.replace(stage, target)
                effect["done"] = True
            self.store.put("change", change["id"], change)
        row = self.track(change["file_id"])
        if change["kind"] == "move":
            row["path"] = change["destination"]
        if change["kind"] != "lyrics":
            path = safe_path(self.root, row["path"])
            row["metadata"], row["duration"] = read_metadata(path)
            row["hash"] = sha(path)
            row["size"] = path.stat().st_size
            row["scan_verified"] = False
        if change.get("lock"):
            row["locks"] = sorted(set(row["locks"]) | set(change["values"]))
        self.refresh_inspection(row)
        change["applied_at"] = stamp()
        self._finish(change, row, False)

    def _check_lyric_target(self, change, row):
        audio = safe_path(self.root, row["path"])
        lyric = safe_path(self.root, change["path"], False)
        if audio.with_suffix(".zh.lrc" if change.get("translation") else ".lrc") != lyric:
            raise ValueError("歌词对应的歌曲路径已变化，请重新核对")
        check_lyric_owner(audio, lyric)

    def _undo(self, change):
        self._preflight(change, True)
        if change["kind"] == "lyrics":
            self._check_lyric_target(change, self.track(change["file_id"]))
        # Preflight all effects before restoring any; interrupted undo is journalled per effect.
        for effect in change["effects"]:
            original = safe_path(self.root, effect["path"], False)
            target = safe_path(self.root, effect["destination"] or effect["path"], False)
            if effect.get("undone"):
                if (sha(original) if original.exists() else None) != effect["before"]:
                    raise ValueError("回退中断后原文件又被修改")
                continue
            original_hash = sha(original) if original.exists() else None
            target_hash = sha(target) if target.exists() else None
            if change.get("undo_started") and original_hash == effect["before"] and (original == target or target_hash is None):
                effect["undone"] = True
                self.store.put("change", change["id"], change)
                continue
            if not effect.get("done") and original_hash == effect["before"] and (original == target or target_hash is None):
                effect["undone"] = True  # This effect never reached its write during partial apply.
                continue
            if not target.exists() or sha(target) != effect["after"]:
                raise ValueError("回退冲突：文件已有后续修改")
            if effect["destination"] and original.exists() and not (change.get("undo_started") and original_hash == effect["before"]):
                raise ValueError("回退原路径已被占用")
            if effect["before"] is not None:
                backup = self.store.path / effect["backup"]
                if not backup.is_file() or sha(backup) != effect["before"]:
                    raise ValueError("回退备份缺失或验证失败")
        change["undo_started"] = True
        self.store.put("change", change["id"], change)
        for effect in reversed(change["effects"]):
            if effect.get("undone"):
                continue
            original = safe_path(self.root, effect["path"], False)
            target = safe_path(self.root, effect["destination"] or effect["path"], False)
            if effect["destination"]:
                original.parent.mkdir(parents=True, exist_ok=True)
                with self.playback_gate:
                    self._preflight(change, True)
                    if not original.exists():
                        os.link(target, original)
                    target.unlink()
            elif effect["before"] is None:
                with self.playback_gate:
                    self._preflight(change, True)
                    target.unlink()
            else:
                temporary = original.parent / (".jiayin-undo-" + change["id"] + original.suffix)
                shutil.copy2(self.store.path / effect["backup"], temporary)
                with self.playback_gate:
                    self._preflight(change, True)
                    os.replace(temporary, original)
            effect["undone"] = True
            self.store.put("change", change["id"], change)
        row = self.track(change["file_id"])
        if change["kind"] == "move":
            row["path"] = change["path"]
        if change["kind"] != "lyrics":
            path = safe_path(self.root, row["path"])
            row["metadata"], row["duration"] = read_metadata(path)
            row["hash"] = sha(path)
        row["locks"] = change.get("old_locks", row["locks"])
        row["scan_verified"] = False
        self.refresh_inspection(row)
        row["size"] = safe_path(self.root, row["path"]).stat().st_size
        self._finish(change, row, True)

    def summary(self, refresh=False):
        rows = [r for r in self.store.all("track") if not r.get("missing")]
        findings = self.findings(refresh=refresh)
        return {"tracks": len(rows), "albums": len({release_key(r) for r in rows}),
                "artists": len({a for r in rows for a in r["metadata"]["artists"]}), "issues": dict(Counter(f["kind"] for f in findings)),
                "scan": self.store.get("scan", "latest"), "drafts": sum(c["status"] == "draft" for c in self.store.all("change"))}
