"""Shared, non-lossy LRC interpretation for scan, editor and server verification."""
import html
import re
import unicodedata
from collections import Counter

CUE = re.compile(r"\[(\d{1,5}):([0-5]\d)(?:[.:](\d{1,3}))?\]")
HEADER = re.compile(r"\[(?:ar|al|ti|au|by|re|ve|length|language|la|id|tool|kana|artist|title|album):[^\]]*\]", re.I)


def clean(value):
    return unicodedata.normalize("NFC", html.unescape(value)).strip()


def parse(text):
    timed, plain, errors = [], [], set()
    offset, previous = 0, -1
    for number, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.strip()
        if not line or HEADER.fullmatch(line):
            continue
        shift = re.fullmatch(r"\[offset:\s*([+-]?\d{1,9})\]", line, re.I)
        if shift:
            offset = int(shift[1])
            continue
        times = []
        while match := CUE.match(line):
            minutes, seconds, fraction = match.groups("")
            times.append(int(minutes)*60000 + int(seconds)*1000 + int(fraction.ljust(3, "0")))
            line = line[match.end():].lstrip()
        if re.search(r"\[\s*\d+\s*[:.]|^\]|^\[offset:|^\d+:\d+.*\]|\ufffd", line, re.I):
            errors.add(number)
        if times:
            if times[0] < previous:
                errors.add(number)
            previous = times[0]
            timed.extend((t, clean(line), number) for t in times)
        elif line:
            plain.append((number, clean(line)))
    if timed:
        errors.update(n for n, _ in plain)
    return {"errors": sorted(errors), "offset": offset, "plain": [t for _, t in plain],
            "cues": sorted((t - offset, value, n) for t, value, n in timed)}


def lyrics_match(source, tracks):
    parsed = parse(source)
    if parsed["errors"]:
        return False
    expected = Counter((t, value) for t, value, _ in parsed["cues"] if value)
    for track in tracks:
        actual = [(cue.get("start"), clean(part)) for cue in track.get("line", [])
                  for part in (cue.get("value") or "").splitlines() if clean(part)]
        if not actual or any("\ufffd" in text for _, text in actual):
            continue
        if not expected and parsed["plain"] == [text for _, text in actual]:
            return True
        offset = track.get("offset") or 0
        if all(isinstance(t, int) for t, _ in actual) and isinstance(offset, int):
            if Counter((t - offset, v) for t, v in actual) == expected:
                return True
    return False
