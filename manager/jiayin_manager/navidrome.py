import hashlib
from collections import defaultdict
import secrets
import os
import sqlite3
import time
from pathlib import Path

import httpx

from .providers import endpoint
from .store import stamp
from .lyrics import lyrics_match, parse
from .files import safe_path, sha, embedded_lyrics


class Navidrome:
    def __init__(self, store, library, transport=None):
        self.store, self.library, self.transport = store, library, transport

    def request(self, method, params=None):
        config = self.store.get("config", "navidrome", {})
        auth = self.store.secret("navidrome-auth")
        if not config or not auth:
            raise ValueError("请先连接 Navidrome 以核对扫描和歌曲身份")
        token, salt = auth.split(":", 1)
        form = {"u": config["username"], "t": token, "s": salt, "v": "1.16.1", "c": "JiayinManager", "f": "json", **(params or {})}
        with httpx.Client(timeout=30, follow_redirects=False, transport=self.transport, trust_env=False) as client:
            try:
                response = client.post(config["url"] + "/rest/" + method + ".view", data=form)
                if response.status_code != 200 or len(response.content) > 16 * 1024 * 1024:
                    raise ValueError("Navidrome 请求失败")
                if method == "getCoverArt" and response.headers.get("content-type", "").startswith("image/"):
                    return {"digest": hashlib.sha256(response.content).hexdigest()}
                body = response.json()["subsonic-response"]
                if body.get("status") != "ok":
                    raise ValueError("Navidrome 拒绝请求，请检查账户权限")
                return body
            except (httpx.HTTPError, KeyError, TypeError):
                raise ValueError("Navidrome 连接或响应失败") from None

    def connect(self, url, username, password, client_server=""):
        url = endpoint(url, local=True)
        client_server = endpoint(client_server or url, local=True)
        if not username or not password:
            raise ValueError("请填写服务器账户和密码")
        salt = secrets.token_hex(12)
        token = hashlib.md5((password + salt).encode()).hexdigest()
        previous, previous_auth = self.store.get("config", "navidrome"), self.store.secret("navidrome-auth")
        self.store.put("config", "navidrome", {"url": url, "username": username, "client_server": client_server})
        self.store.set_secret("navidrome-auth", token + ":" + salt)
        try:
            ping = self.request("ping")
            if ping.get("type", "").lower() != "navidrome":
                raise ValueError("首版管理后台仅对 Navidrome 开放扫描与迁移")
            if previous and (previous["url"] != url or previous["username"] != username):
                raise ValueError("此后台已绑定其他服务器账户；请使用独立数据目录部署另一实例")
            self.store.put("config", "navidrome", {"url": url, "username": username, "client_server": client_server, "version": ping.get("serverVersion", "未知")})
        except Exception:
            if previous:
                self.store.put("config", "navidrome", previous)
            else:
                self.store.delete("config", "navidrome")
            self.store.set_secret("navidrome-auth", previous_auth)
            raise
        return self.capture()

    def catalog(self):
        songs, offset = [], 0
        while True:
            batch = self.request("search3", {"query": "", "songCount": "500", "songOffset": str(offset), "artistCount": "0", "albumCount": "0"}).get("searchResult3", {}).get("song", [])
            songs.extend(batch)
            if len(batch) < 500:
                return songs
            offset += 500
            if offset > 500000:
                raise ValueError("曲库规模超出首版上限")

    def capture(self):
        return self._capture()

    def _capture(self):
        revision = self.store.track_revision()
        songs = self.catalog()
        physical = self.physical_paths(songs)
        by_path = {}
        for song in songs:
            path = song.get("path", "").replace("\\", "/").lstrip("/")
            by_path.setdefault(path, []).append(song)
        by_id = {s["id"]: s for s in songs}
        updates = []
        mapped = 0
        for row in self.store.all("track"):
            if row.get("missing") or row.get("read_error"):
                continue
            candidates = physical.get(row["path"], []) if physical is not None else by_path.get(row["path"], [])
            if physical is not None:
                candidates = [s for s in candidates if s.get("size") == row["size"]]
            if physical is None and not candidates and row.get("server_id"):
                candidates = [by_id[row["server_id"]]] if row["server_id"] in by_id else []
            # Paths may be virtual. Do not infer identity from title/artist alone.
            if len(candidates) != 1 or abs(candidates[0].get("duration", 0) - row["duration"]) > 3:
                continue
            song = candidates[0]
            before = row.copy()
            if row.get("server_id") and row["server_id"] != song["id"]:
                # A new server identity needs explicit reconciliation, never inherit overlays.
                continue
            row["server_id"] = song["id"]
            row.setdefault("baseline_server_id", song["id"])
            row["album_id"] = song.get("albumId", "")
            row["artist_refs"] = [a["id"] for a in song.get("artists", []) if a.get("id")]
            if before != row:
                updates.append(("track", row["id"], row))
            updates.append(("server-before", row["id"], song))
            mapped += 1
        playlists = {}
        for p in self.request("getPlaylists").get("playlists", {}).get("playlist", []):
            detail = self.request("getPlaylist", {"id": p["id"]}).get("playlist", {})
            playlists[p["id"]] = {"name": p.get("name", ""), "ids": [s["id"] for s in detail.get("entry", [])]}
        with self.library.operation, self.store.transaction():
            if self.store.track_revision() != revision:
                raise ValueError("备份期间曲库发生变化，请重新获取基线")
            self.store.put_many(updates)
            self.store.put("server-snapshot", "latest", {"at": stamp(), "songs": songs})
            self.store.put("server-state", "latest", {"at": stamp(), "songs": {s["id"]: {"starred": bool(s.get("starred")), "play_count": s.get("playCount", 0)} for s in songs}, "playlists": playlists})
        return {"count": len(songs), "mapped": mapped, "unmapped": sum(not r.get("missing") and not r.get("server_id") for r in self.store.all("track"))}

    def physical_paths(self, songs):
        """Read actual paths from the explicitly mounted DB; API paths may be virtual.

        Only IDs visible to this connected API account, with matching size and
        duration in both sources, may be considered. Never join on song names.
        """
        configured = os.getenv("JIAYIN_NAVIDROME_DB", "")
        if not configured:
            return None
        if not Path(configured).is_file():
            raise ValueError("只读 Navidrome 数据库挂载不存在，无法核对实际路径")
        visible = {s["id"]: s for s in songs}
        result = {}
        try:
            with sqlite3.connect(Path(configured).resolve().as_uri() + "?mode=ro", uri=True, timeout=30) as db:
                for server_id, path, duration, size in db.execute("SELECT id,path,duration,size FROM media_file"):
                    song = visible.get(server_id)
                    if not song or song.get("size") != size or abs(song.get("duration", 0) - duration) > 3:
                        continue
                    # Only music-root-relative paths are accepted. Absolute paths
                    # require an explicit root mapping rather than prefix guessing.
                    path = str(path).replace("\\", "/")
                    if path.startswith("/") or any(p in {"", ".", ".."} or ":" in p for p in path.split("/")):
                        continue
                    result.setdefault(path, []).append(song)
        except sqlite3.Error:
            raise ValueError("无法读取 Navidrome 实际路径；请检查只读数据库挂载与版本") from None
        return result

    def backup_database(self, job_id):
        configured = os.getenv("JIAYIN_NAVIDROME_DB", "")
        if not configured or not Path(configured).is_file():
            raise ValueError("写入真实曲库前需配置只读 Navidrome 数据库挂载，以建立一致性备份")
        target = self.store.path / "database-backups" / (job_id + ".sqlite3")
        target.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(Path(configured).resolve().as_uri() + "?mode=ro", uri=True, timeout=30) as source:
            with sqlite3.connect(target) as destination:
                source.backup(destination)
                if destination.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("服务器数据库备份验证失败")
        os.chmod(target, 0o600)
        return target.name

    def bind(self, file_id, server_id):
        row = self.library.track(file_id)
        songs = self.catalog()
        song = next((s for s in songs if s["id"] == server_id), None)
        if not song or abs(song.get("duration", 0) - row["duration"]) > 3:
            raise ValueError("服务器曲目不存在或时长不符")
        if any(r.get("server_id") == server_id and r["id"] != file_id and not r.get("missing") for r in self.store.all("track")):
            raise ValueError("此服务器曲目已绑定其他文件")
        if row.get("server_id") and row["server_id"] != server_id:
            if row.get("relationships") or row.get("published_revision"):
                raise ValueError("旧身份已有发布记录，请先核对原绑定，不能直接迁移到其他歌曲")
        row["server_id"] = server_id
        row["album_id"] = song.get("albumId", "")
        row["artist_refs"] = [a["id"] for a in song.get("artists", []) if a.get("id")]
        if not any(c["file_id"] == file_id and c.get("effects") for c in self.store.all("change")):
            row["baseline_server_id"] = server_id
        self.store.put("track", row["id"], row)
        self.store.put("server-before", row["id"], song)
        return {"bound": True}

    def start_scan(self):
        return self.request("startScan").get("scanStatus", {})

    def verify(self, job_id=None):
        # Network work never holds the writer lock. Reject a stale snapshot at commit.
        config = self.store.get("config", "navidrome")
        revision = self.store.track_revision()
        status = self.request("getScanStatus").get("scanStatus", {})
        if status.get("scanning"):
            raise ValueError("Navidrome 仍在扫描，请稍后核对")
        results = []
        job = self.store.get("job", job_id) if job_id else None
        if job_id and not job:
            raise ValueError("核对任务不存在")
        if job and job["status"] not in {"awaiting_scan", "verified"}:
            raise ValueError("请先完成文件任务，再进行服务器核对")
        job_changes = [self.store.get("change", i) for i in job["ids"]] if job else []
        metadata_job = bool(job_changes) and all(c["kind"] in {"tags", "lyrics", "artwork"} for c in job_changes)
        before_job = self.store.get("server-before-job", job_id, {}) if job else {}
        baseline = self.store.get("server-state-job", job_id) if job_id else None
        baseline = baseline or self.store.get("server-state", "latest", {})
        ids = {c["file_id"] for c in job_changes} if job else None
        rows = [self.store.get("track", fid) for fid in sorted(ids)] if job else self.store.all("track")
        rows = [r for r in rows if r and not r.get("missing")]
        playlist_ok = True
        if metadata_job and self.store.get("config", "navidrome") and all(r.get("server_id") for r in rows):
            songs = [self.request("getSong", {"id": r["server_id"]}).get("song", {}) for r in rows]
        else:
            songs = self.catalog()
        by_id = {song["id"]: song for song in songs if song.get("id")}
        if not metadata_job:
            for pid, previous in baseline.get("playlists", {}).items():
                current = self.request("getPlaylist", {"id": pid}).get("playlist", {})
                if previous["ids"] != [s["id"] for s in current.get("entry", [])]:
                    playlist_ok = False
        groups = defaultdict(list)
        evaluated = {}
        for row in rows:
            fid = row["id"]
            edits = [c for c in job_changes if c["file_id"] == fid]
            fields = {key for c in edits for key in c["values"]}
            if not job and row.get("pending_verification"):
                results.append({"file_id": fid, "ok": False, "detail": "请从对应文件任务核对，避免跳过获批字段"})
                continue
            if row.get("read_error"):
                results.append({"file_id": fid, "ok": False, "detail": "文件暂时不可读，保留上次记录"})
                continue
            if job:
                conflict = self._conflict(job, edits, row)
                if conflict:
                    results.append({"file_id": fid, "ok": False, "detail": conflict})
                    continue
            song = by_id.get(row.get("server_id"))
            m = row["metadata"]
            ok = bool(song and song["id"] == row.get("baseline_server_id", song["id"]) and song.get("title", "") == m["title"] and song.get("album", "") == m["album"] and abs(song.get("duration", 0) - row["duration"]) <= 3)
            mismatch = []
            if ok:
                for plural, singular in (("artists", "artist"), ("genres", "genre")):
                    actual = [a["name"] for a in song.get(plural, [])]
                    if not actual and song.get(singular):
                        actual = [song[singular]]
                    if actual or plural in fields or len(m[plural]) > 1:
                        if actual != m[plural]:
                            mismatch.append(plural)
                if ("artist_credit" in fields or "artists" in fields) and song.get("artist") != m["artist_credit"]:
                    mismatch.append("artist_credit")
                if ("album_artists" in fields or song.get("albumArtist")) and not song.get("albumArtists") and (
                        [song["albumArtist"]] if song.get("albumArtist") else []) != m["album_artists"]:
                    mismatch.append("album_artists")
                for key, api in (("track", "track"), ("disc", "discNumber")):
                    if key in fields and (api not in song or str(song[api]) != m[key].split("/")[0]):
                        mismatch.append(key)
                for key, api in (("date", "releaseDate"), ("original_date", "originalReleaseDate")):
                    if key not in fields:
                        continue
                    parts = m[key].split("-")
                    actual = song.get(api) or {}
                    if not actual and key == "date" and song.get("year"):
                        actual = {"year": song["year"]}
                    if not isinstance(actual, dict) or any(str(actual.get(name, "")).zfill(len(v)) != v
                            for name, v in zip(("year", "month", "day"), parts)):
                        mismatch.append(key)
                if mismatch:
                    ok = False
            # Navidrome can mirror performers into albumArtists when the tag is
            # absent. Only an exact performer-only change can pass in this case.
            inferred_album = False
            if ok and song.get("albumArtists"):
                album_names = [a["name"] for a in song["albumArtists"]]
                performer_edits = [c for c in job_changes if c["file_id"] == row["id"]]
                inferred_album = bool(
                    performer_edits and not job.get("undo") and not m["album_artists"]
                    and not m["compilation"] and len(m["artists"]) > 1
                    and album_names == m["artists"] == [a["name"] for a in song.get("artists", [])]
                    and song.get("artist") == m["artist_credit"]
                    and all(c["kind"] == "tags" and "artists" in c["values"]
                            and set(c["values"]) <= {"artists", "artist_credit"}
                            and all(m[k] == v for k, v in c["values"].items()) for c in performer_edits))
                ok = album_names == m["album_artists"]
            metadata_ok = ok
            if inferred_album:
                ok = True
            lyric_only = job_changes and all(c["kind"] in {"lyrics", "artwork"} for c in job_changes if c["file_id"] == row["id"])
            if lyric_only:
                # A lyric encoding conversion must preserve the original server
                # tags. Existing tag discrepancies (e.g. inferred album artist)
                # are independent and must not masquerade as a lyric failure.
                previous_song = before_job.get(row["id"]) or self.store.get("server-before", row["id"])
                baseline_fields = ("id", "title", "album", "artist", "duration", "artists", "albumArtists", "genres", "genre")
                ok = bool(song and previous_song and all(song.get(k) == previous_song.get(k) for k in baseline_fields))
            issues = []
            if ok and any(c["kind"] == "lyrics" for c in edits):
                issues.extend(self._lyrics(row, edits, job["undo"]))
            if ok and any(c.get("artwork") for c in edits):
                cover = row.get("inspection", {}).get("cover_hash")
                if song.get("coverArt"):
                    if not cover or self.request("getCoverArt", {"id": song["coverArt"]}).get("digest") != cover:
                        issues.append("服务器封面内容未对应或已转码")
                elif cover:
                    issues.append("服务器未返回封面")
            ok = ok and not issues
            user_state_changed = False
            if ok:
                previous = baseline.get("songs", {}).get(song["id"])
                user_state_changed = not (playlist_ok and (previous is None or previous["starred"] == bool(song.get("starred")) and song.get("playCount", 0) >= previous["play_count"]))
                # Tag/lyric/artwork jobs never call user-state write APIs. Once the
                # same song identity and approved fields are verified, concurrent
                # listening, favorites or playlist edits must remain the user's
                # current choices, rather than block publishing corrected tags.
                if not metadata_job:
                    ok = not user_state_changed
            if ok:
                row["album_id"] = song.get("albumId", "")
                row["artist_refs"] = [a["id"] for a in song.get("artists", []) if a.get("id")]
            row["scan_verified"] = bool(ok and metadata_ok)
            detail = ("歌词任务：原服务器 ID 与标签保持一致" if lyric_only else "身份与字段已核对") if ok else "ID 或标签未对应，保留待核对；不会按同名自动迁移"
            if inferred_album and ok:
                detail = "合唱署名已核对，服务器使用演唱者作为默认专辑歌手，未开放目录迁移"
            if issues:
                detail = "，".join(issues)
            elif not ok and mismatch:
                detail = "服务器字段不一致或未提供 · " + "、".join(mismatch)
            elif ok and "lyrics" in fields:
                detail += "，歌词内容已核对"
            if ok and metadata_job:
                detail += "，收藏和歌单保留服务器当前状态"
            result = {"file_id": fid, "ok": ok, "detail": detail}
            local = fields - {"title", "album", "artists", "artist_credit", "album_artists", "genres",
                              "date", "original_date", "track", "disc", "lyrics"}
            if local:
                result["local_only"] = sorted(local)
                result["detail"] += "，仅本地文件核对 " + "、".join(sorted(local))
            results.append(result)
            evaluated[fid] = (row, song, metadata_ok, inferred_album)
        if job:
            # Lyrics and cover requests can take time. Re-read local evidence after
            # all remote responses, before publishing any member of a group.
            for result in results:
                if result["ok"]:
                    fid = result["file_id"]
                    row = evaluated[fid][0]
                    checked = [c for c in job_changes if c["file_id"] == fid]
                    problem = self._conflict(job, checked, row)
                    if problem:
                        result.update(ok=False, detail=problem)
            for missing in sorted(ids - {r["file_id"] for r in results}):
                results.append({"file_id": missing, "ok": False, "detail": "曲库中缺少目标文件，无法核对"})
        if job:
            for c in job_changes:
                if c["kind"] == "move":
                    groups["move"].append(c["file_id"])
                if set(c["values"]) & {"album", "album_artists", "release_id", "album_version", "date"}:
                    groups["album"].append(c["file_id"])
            for members in groups.values():
                if any(not r["ok"] and r["file_id"] in members for r in results):
                    for result in results:
                        if result["file_id"] in members and result["ok"]:
                            result.update(ok=False, detail="等待同组专辑或目录的其他项目核对")
        with self.library.operation, self.store.transaction():
            if revision != self.store.track_revision() or config != self.store.get("config", "navidrome"):
                raise ValueError("核对期间曲库发生变化，请仅重新核对")
            for result in results:
                fid = result["file_id"]
                if fid not in evaluated:
                    current = self.store.get("track", fid)
                    saved = job.get("versions", {}).get(fid) if job else None
                    if current and saved and current.get("file_version") == saved.get("file_version"):
                        current.update(scan_verified=False, pending_verification=True,
                                       last_verification={**result, "at": stamp(), "job_id": job_id})
                        self.store.put("track", fid, current)
                    continue
                row, song, metadata_ok, inferred = evaluated[fid]
                row["scan_verified"] = bool(result["ok"] and metadata_ok)
                if job:
                    row["pending_verification"] = not result["ok"]
                row["last_verification"] = {**result, "at": stamp(), "job_id": job_id}
                if result["ok"]:
                    self.store.put("identity", fid, {"file_id": fid, "server_id": song["id"], "hash": row["hash"], "at": stamp()})
                    if job_id and row.get("published_job") != job_id:
                        counter = self.store.get("revision", "counter", 0) + 1
                        self.store.put("revision", "counter", counter)
                        row.update(published_server_id=row["server_id"], published_revision=counter,
                                   published_hash=row["hash"], published_job=job_id, published_cover=song.get("coverArt", ""),
                                   published_metadata=row["metadata"] if metadata_ok or inferred else {},
                                   published_refs={k: song[k] for k in ("albumId", "artistId", "artists", "albumArtists") if song.get(k) is not None})
                self.store.put("track", fid, row)
            if job:
                passed = sum(r["ok"] for r in results)
                complete = bool(results and passed == len(results))
                job.update(status="verified" if complete else "awaiting_scan", checked=passed, updated=stamp(),
                           stage="核对完成" if complete else "部分已核对" if passed else "等待重新核对", verification=results)
                self.store.put("job", job_id, job)
                self._report(job)
            self.store.put("verification", "latest", {"at": stamp(), "results": results})
        return results

    def _report(self, job):
        parents = {c.get("correction_id") for c in (self.store.get("change", cid) for cid in job["ids"])}
        if job.get("correction_id"):
            parents.add(job["correction_id"])
        for key in parents - {None}:
            item = self.store.get("correction", key)
            if not item or item["status"] in {"withdrawn", "rejected", "undone"}:
                continue
            if job["undo"] and job["status"] == "verified":
                undone = set(item.get("undone_ids", [])) | set(job["ids"]).intersection(item["ids"])
                complete = set(item.get("accepted_ids", item["ids"])) <= undone
                item.update(status="undone" if complete else "partly_undone", undone_ids=sorted(undone),
                            stage="已回退" if complete else "部分已回退")
            elif item.get("job_id") == job["id"] and not item.get("undone_ids"):
                item.update(status=job["status"], stage=job["stage"], updated=stamp())
                item["message"] = next((r["detail"] for r in job["verification"] if not r["ok"]), "")
            else:
                continue
            self.store.put("correction", key, item)

    def _conflict(self, job, edits, row):
        saved = job.get("versions", {}).get(row["id"])
        if not saved:
            return "旧任务缺少可验证的版本记录，请人工核对"
        if not row.get("server_id") or len(self.store.bound_tracks(row["server_id"])) != 1:
            return "目标未绑定或存在重复身份，请先核对绑定"
        if any(row.get(k) != v for k, v in saved.items()):
            return "有后续修改或绑定变化，旧任务不能发布当前内容"
        try:
            if sha(safe_path(self.library.root, row["path"])) != saved["hash"]:
                return "文件已发生后续修改"
            for c in edits:
                if c["status"] != ("undone" if job["undo"] else "applied"):
                    return "条目状态已变化，请重新核对"
                for effect in c["effects"]:
                    if not effect["path"].lower().endswith(".lrc"):
                        continue
                    path = effect["path"] if job["undo"] else effect.get("destination") or effect["path"]
                    lyric = safe_path(self.library.root, path, False)
                    if (sha(lyric) if lyric.exists() else None) != effect["before" if job["undo"] else "after"]:
                        return "歌词文件已发生后续修改"
        except (OSError, ValueError):
            return "目标文件缺失或无法读取"
        return ""

    def _lyrics(self, row, changes, undo):
        remote = self.request("getLyricsBySongId", {"id": row["server_id"]})
        tracks = list(remote.get("lyricsList", {}).get("structuredLyrics", []))
        issues = []
        for c in sorted(changes, key=lambda c: bool(c.get("translation"))):
            if c["kind"] != "lyrics":
                continue
            translation = c.get("translation")
            text = c["before" if undo else "values"]["lyrics"]
            if undo and c["before_hash"] is None:
                # Absence is not proof if the server still has the removed text.
                if lyrics_match(c["values"]["lyrics"], tracks):
                    issues.append("回退后服务器仍返回原修改内容")
                elif tracks and not translation:
                    embedded = embedded_lyrics(safe_path(self.library.root, row["path"]))
                    if not any(lyrics_match(e["text"], tracks) for e in embedded):
                        issues.append("回退后的歌词来源尚未确认")
                continue
            bad = parse(text)["errors"]
            if bad:
                issues.append("歌词时间轴异常，行 " + "、".join(map(str, bad[:10])))
                continue
            match = next((i for i, t in enumerate(tracks) if lyrics_match(text, [t])), None)
            if match is None:
                issues.append("本机文件已核对，服务器未返回对应译文" if translation else "服务器尚未返回对应歌词或时间轴不一致")
            else:
                tracks.pop(match)
        return issues

    def client_catalog(self):
        config = self.store.get("config", "navidrome", {})
        return {"server": config.get("client_server") or config.get("url", ""), "username": config.get("username", ""), "tracks": [
            {"id": r["server_id"], "region": r["metadata"]["region"], "language": r["metadata"]["language"], "albumVersion": r["metadata"]["album_version"]}
            for r in self.store.all("track") if r.get("scan_verified") and r.get("server_id") and not r.get("missing")]}
