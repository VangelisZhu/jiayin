"""Derived views over physical files. Never infer recording identity from a title."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import re
from threading import Lock
import unicodedata



def norm(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def key(*parts):
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def number(value):
    first = str(value or "").split("/")[0]
    return int(first) if re.fullmatch(r"[0-9]{1,5}", first) else 0


def release_key(row):
    m = row["metadata"]
    if m["release_id"]:
        return "release:" + m["release_id"]
    if row.get("album_id"):
        return "server:" + row["album_id"]
    if not m["album"]:
        return "file:" + row["id"]
    artists = m["album_artist_ids"] or m["album_artists"] or (
        ["Various Artists"] if m["compilation"] else m["artists"][:1])
    return key(norm(m["album"]), sorted(map(norm, artists)), m["date"] or m["original_date"], m["album_version"])


def positions(rows):
    slots = defaultdict(list)
    for r in rows:
        m = r["metadata"]
        track = number(m["track"])
        if track:
            slots[(number(m["disc"]) or 1, track)].append(r["id"])
    return slots


def group_report(rows, fingerprints):
    groups = defaultdict(lambda: defaultdict(list))
    info = {}
    for r in rows:
        if r.get("missing"):
            continue
        m, fid = r["metadata"], r["id"]
        info[fid] = r
        groups["albums"][release_key(r)].append(fid)
        if m["title"] and m["artists"]:
            artists = m["artist_ids"] or r.get("artist_refs") or list(map(norm, m["artists"]))
            groups["versions"][key(norm(m["title"]), sorted(artists))].append(fid)
        if r.get("hash"):
            groups["identical"][r["hash"]].append(fid)
        fp = fingerprints.get(fid, {})
        if fp.get("hash") == r["hash"]:
            for k in ("pcm", "fingerprint"):
                if fp.get(k):
                    groups[k][fp[k]].append(fid)
        for i, name in enumerate(m["artists"]):
            ids = m["artist_ids"] or r.get("artist_refs", [])
            ref = ids[i] if len(ids) == len(m["artists"]) else "name:" + norm(name)
            groups["artists"][(ref, name)].append(fid)
        for field in ("genres", "date", "track", "language", "album_artists", "region"):
            if not m[field]:
                groups["missing_" + field][release_key(r)].append(fid)
        for flag in ("cover_missing", "cover_small", "lyrics_missing", "lyrics_broken", "lyrics_timeline", "read_only"):
            if r.get("inspection", {}).get(flag):
                groups[flag][release_key(r)].append(fid)
        if len(m["artists"]) == 1 and re.search(r"\b(feat|ft)\b|[&/、+×]|合唱|对唱", m["artist_credit"] + " " + m["title"], re.I):
            groups["collaboration"][release_key(r)].append(fid)
    for album, ids in groups["albums"].items():
        slots = positions([info[i] for i in ids])
        if any(len(items) > 1 for items in slots.values()):
            groups["collision"][album] = ids
        if len({info[i].get("inspection", {}).get("cover_hash") for i in ids} - {None, ""}) > 1:
            groups["cover_mixed"][album] = ids
    result = defaultdict(list)
    for kind, values in groups.items():
        for label, ids in values.items():
            if kind in ("identical", "pcm", "fingerprint", "versions") and len(ids) < 2:
                continue
            if kind == "versions" and len({release_key(info[i]) for i in ids}) < 2:
                continue
            if kind in ("pcm", "fingerprint") and len({info[i]["hash"] for i in ids}) == 1:
                continue
            m = info[ids[0]]["metadata"]
            durations = [info[i]["duration"] for i in ids]
            title = label[1] if kind == "artists" else (m["title"] if kind in ("versions", "identical", "pcm", "fingerprint") else m["album"])
            result[kind].append({"id": key(kind, label, sorted((i, info[i]["hash"]) for i in ids)),
                                 "name": title or "未命名", "ids": ids,
                                 "credit": " / ".join(m["album_artists"]) or m["artist_credit"],
                                 "date": m["date"], "version": m["album_version"],
                                 "duration_conflict": kind == "versions" and max(durations) - min(durations) > 3})
    return dict(result)


class Catalog:
    def __init__(self, store):
        self.store = store
        self.lock = Lock()
        self.version = -1
        self.search = {}

    def read(self):
        with self.lock:
            revision = self.store.track_revision()
            if self.version != revision:
                fps = {v["id"]: v for v in self.store.all("fingerprint")}
                rows = [r for r in self.store.all("track") if not r.get("missing")]
                self.groups = group_report(rows, fps)
                self.search = {r["id"]: norm(json.dumps(r["metadata"], ensure_ascii=False) + " " + r["path"]) for r in rows}
                self.rows = {r["id"]: r for r in rows}
                self.lookup = {g["id"]: g for groups in self.groups.values() for g in groups}
                self.version = revision
            return self.groups, self.rows, self.lookup


def inspect_file(path):
    import mutagen
    from io import BytesIO
    from PIL import Image
    from .files import broken, READ_ONLY
    from .media_check import ASF, asf_cover
    audio = mutagen.File(path)
    tags = audio.tags or {}
    pictures = getattr(audio, "pictures", []) or (tags.getall("APIC") if hasattr(tags, "getall") else tags.get("covr", []))
    cover = next((p for p in pictures if getattr(p, "type", 3) == 3), None)
    if isinstance(audio, ASF):
        cover = asf_cover(tags)
    details = {"cover_missing": cover is None, "read_only": path.suffix.lower() in READ_ONLY}
    if cover is not None:
        raw = getattr(cover, "data", cover)
        if isinstance(raw, bytes):
            details["cover_hash"] = sha256(raw).hexdigest()
            try:
                with Image.open(BytesIO(raw)) as pic:
                    details["cover_small"] = min(pic.size) < 500
                    details["dimensions"] = list(pic.size)
            except (OSError, ValueError, Image.DecompressionBombError):
                details["cover_missing"] = True
    lrc = path.with_suffix(".lrc")
    details["lyrics_missing"] = not lrc.is_file()
    if not details["lyrics_missing"] and not lrc.is_symlink() and lrc.stat().st_size <= 2_000_000:
        try:
            text = lrc.read_text("utf-8-sig")
            details["lyrics_broken"] = broken(text)
            from .lyrics import parse
            report = parse(text)
            details["lyrics_lines"] = report["errors"][:50]
            details["lyrics_timeline"] = bool(report["errors"] or
                any(t > (audio.info.length + 5) * 1000 for t, _, _ in report["cues"]))
        except UnicodeError:
            details["lyrics_broken"] = True
    return details


def file_stamp(path):
    def stat(p):
        if p.is_symlink() or not p.is_file():
            return None
        s = p.stat()
        return [s.st_size, s.st_mtime_ns]
    return [stat(path), stat(path.with_suffix(".lrc")), stat(path.with_suffix(".zh.lrc"))]
