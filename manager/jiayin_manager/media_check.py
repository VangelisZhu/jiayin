"""Local file classification. Never run a decoder with arbitrary URLs."""
import json
import os
import subprocess

from mutagen.asf import ASF
from mutagen.asf._objects import HeaderObject


class FormatMismatch(ValueError):
    pass


class ProbeFailed(ValueError):
    pass


def has_asf_header(path):
    with path.open("rb") as stream:
        prefix = stream.read(16)
        if prefix[:3] == b"ID3" and len(prefix) >= 10 and max(prefix[6:10]) < 128:
            length = 0
            for byte in prefix[6:10]:
                length = length * 128 + byte
            stream.seek(length + 10)
            prefix = stream.read(16)
        return prefix == HeaderObject.GUID


def has_video(path):
    # Album art is exposed by FFmpeg as an attached video stream.
    try:
        result = subprocess.run(
            [os.getenv("JIAYIN_FFPROBE", "ffprobe"), "-v", "error",
             "-protocol_whitelist", "file", "-show_entries",
             "stream=codec_type:stream_disposition=attached_pic", "-of", "json",
             "-i", str(path)], timeout=15, check=True, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        streams = json.loads(result.stdout)["streams"]
        return any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
                   for s in streams)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise ProbeFailed("媒体探测失败") from exc


def classify(path):
    suffix = path.suffix.lower()
    if suffix in (".mp4", ".m4a", ".wma", ".asf") and has_video(path):
        return "video"
    if suffix == ".mp3" and has_asf_header(path):
        raise FormatMismatch("MP3 扩展名与 ASF 容器不符")
    return "audio"


def check_format(path, audio):
    # Mutagen sniffs headers even when the file name is misleading.
    from mutagen.flac import FLAC
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4
    from mutagen.wave import WAVE
    from mutagen.aiff import AIFF
    from mutagen.monkeysaudio import MonkeysAudio
    from mutagen.oggvorbis import OggVorbis
    from mutagen.oggopus import OggOpus
    formats = {".mp3": MP3, ".flac": FLAC, ".wav": WAVE, ".mp4": MP4, ".m4a": MP4,
               ".aiff": AIFF, ".aif": AIFF, ".ape": MonkeysAudio, ".wma": ASF, ".asf": ASF,
               ".ogg": (OggVorbis, OggOpus), ".opus": OggOpus}
    expected = formats.get(path.suffix.lower())
    if expected and not isinstance(audio, expected):
        raise FormatMismatch(type(audio).__name__)


def asf_metadata(audio):
    tags = audio.tags or {}

    def values(*keys):
        for key in keys:
            entries = [str(x).strip() for x in tags.get(key, []) if str(x).strip()]
            if entries:
                return entries
        return []

    def first(*keys):
        return next(iter(values(*keys)), "")

    return dict(title=first("Title"), artist_credit=first("Author"),
                artists=values("WM/Artist", "Author"), album=first("WM/AlbumTitle"),
                album_artists=values("WM/AlbumArtist"), date=first("WM/Year", "date"),
                track=first("WM/TrackNumber"), disc=first("WM/PartOfSet"),
                genres=values("WM/Genre"), language=first("WM/Language"))


def asf_cover(tags):
    for entry in tags.get("WM/Picture", []):
        raw = entry.value
        if not isinstance(raw, bytes) or len(raw) < 10 or raw[0] != 3:
            continue
        n = int.from_bytes(raw[1:5], "little")
        if 0 < n <= len(raw) - 9 and raw[-n-2:-n] == b"\x00\x00":
            return raw[-n:]
    return None
