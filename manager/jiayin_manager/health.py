"""Compare visible server identities against the last local scan without binding or writing files."""
from collections import Counter
from .store import stamp

REASONS = {
    "HeaderNotFoundError": "无法读取音频帧，请检查真实格式和文件完整性",
    "FormatMismatch": "扩展名与实际音频格式不一致",
    "ProbeFailed": "无法探测音视频轨道，请检查文件与 ffprobe",
    "PermissionError": "没有读取权限，请检查挂载和权限",
    "FileNotFoundError": "文件已移动或暂时不可用",
}


def report(library, nav):
    store = library.store
    revision = store.track_revision()
    config = store.get("config", "navidrome")
    scan = store.get("scan", "latest", {})
    connected = bool(config)
    songs = nav.catalog() if connected else []
    physical = nav.physical_paths(songs) if connected else None
    ids = {s["id"]: s for s in songs}
    if len(ids) != len(songs):
        raise ValueError("服务器返回了重复 ID，请在扫描结束后重试")
    tracks = [r for r in store.all("track") if not r.get("missing")]
    by_path = {r["path"]: r for r in tracks}
    bindings = Counter(r.get("server_id") for r in tracks)
    pending = set(ids)
    issues = []
    matched = 0

    def issue(kind, path, message, retry=True):
        issues.append({"kind": kind, "path": path, "detail": message, "retry": bool(path and retry)})

    failed = set()
    for error in scan.get("errors", []):
        path, code = error["path"], error["error"]
        failed.add(path)
        detail = REASONS.get(code, "无法读取，请检查文件或挂载")
        if error.get("reason"):
            detail += " · " + error["reason"]
        issue("file", path, f"{detail}（{code}）")
        for song in (physical or {}).get(path, []):
            pending.discard(song["id"])
    for path in scan.get("videos", []):
        issue("video", path, "检测到视频轨，已保留原文件并从歌曲统计中排除")
    for path, row in by_path.items():
        sid = row.get("server_id")
        candidates = physical.get(path, []) if physical is not None else ([ids[sid]] if sid in ids else [])
        pending.difference_update(s["id"] for s in candidates)
        if path in failed:
            continue
        if row.get("read_error"):
            issue("file", path, "文件暂时无法读取")
        elif not connected:
            continue
        elif len(candidates) != 1:
            issue("index", path, "同一路径对应多个 ID，请核对" if candidates else "服务器未匹配到此文件，请检查路径、权限及索引")
        else:
            song = candidates[0]
            problems = []
            if song.get("size") != row["size"]:
                problems.append(f"大小不同，后台 {row['size']} 字节，服务器 {song.get('size', '未知')} 字节")
            if not song.get("duration") or abs(song["duration"] - row["duration"]) > 3:
                problems.append(f"时长异常，后台 {row['duration']} 秒，服务器 {song.get('duration', 0)} 秒")
            if not sid:
                problems.append("尚未绑定")
            elif song["id"] != sid or bindings[sid] != 1:
                problems.append("绑定的歌曲 ID 不一致或被重复使用")
            if problems:
                issue("index", path, " · ".join(problems))
            else:
                matched += 1
    paths = {s["id"]: p for p, group in (physical or {}).items() for s in group}
    for sid in sorted(pending):
        issue("remote", paths.get(sid) or ids[sid].get("title") or sid,
              "仅在服务器找到，或数据库与接口信息不一致。请核对后重新体检", False)
    if (revision != store.track_revision() or config != store.get("config", "navidrome")
            or scan != store.get("scan", "latest", {})):
        raise ValueError("核对期间曲库已变化，请重新检查")
    return {"checked_at": stamp(), "scanned_at": scan.get("at"), "local": len(tracks),
            "remote": len(ids) if connected else None, "matched": matched if connected else None,
            "physical": physical is not None, "issues": issues}
