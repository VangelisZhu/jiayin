package com.eddyizm.tempus.jiayin.core

object LyricsEngine {
    // Navidrome may emit one timestamp for several lines, or join them with newlines.
    // Keep ambiguous voices together rather than hiding one in original-only mode.
    private fun groupCues(lines: List<LyricLine>, inferChinese: Boolean): List<LyricLine> {
        val result = mutableListOf<LyricLine>()
        var start = 0
        while (start < lines.size) {
            val first = lines[start]
            var end = start + 1
            if (first.timeMs != null) {
                while (end < lines.size && lines[end].timeMs == first.timeMs) end++
            }
            if (first.timeMs == null || (end == start + 1 && '\n' !in first.original)) {
                result += first
            } else {
                val texts = lines.subList(start, end).flatMap { it.original.lines() }
                    .map { it.trim() }.filter { it.isNotBlank() }.distinct()
                val chinese = if (inferChinese && texts.size == 2) texts.singleOrNull { text ->
                    text.any { it in '一'..'鿿' } && text.none { it in 'ぁ'..'ヿ' || it in '가'..'힣' }
                } else null
                val other = texts.singleOrNull { it != chinese }
                result += if (chinese != null && other != null &&
                    other.any { it in 'ぁ'..'ヿ' || it in '가'..'힣' || it in 'A'..'Z' || it in 'a'..'z' }) {
                    first.copy(original = other, translation = chinese)
                } else first.copy(original = texts.joinToString("\n"))
            }
            start = end
        }
        return result
    }

    private fun LyricTrack.chinese() = language.lowercase().let {
        it.startsWith("zh") || it == "chi" || it == "cmn"
    }

    fun pair(songId: String, tracks: List<LyricTrack>): Lyrics? {
        val usable = tracks.filter { t -> t.lines.any { it.original.isNotBlank() } }
        val main = usable.firstOrNull { it.kind != "translation" && !it.chinese() }
            ?: usable.firstOrNull { it.kind != "translation" } ?: usable.firstOrNull() ?: return null
        val translated = usable.firstOrNull { it !== main && it.chinese() }
            ?: usable.firstOrNull { it !== main && it.kind == "translation" }
        val original = groupCues(main.lines, translated == null && !main.chinese())
            .map { it.copy(timeMs = it.timeMs?.plus(main.offsetMs)) }
        if (translated == null) return Lyrics(songId, original, main.language)
        val translations = translated?.lines.orEmpty().map { it.copy(timeMs = it.timeMs?.plus(translated?.offsetMs ?: 0)) }
        val used = mutableSetOf<Int>()
        val paired = original.mapIndexed { i, line ->
            // A translation can have multiple cues per original line. Associate to the
            // original's time interval, allowing 350 ms source rounding, never index-zip.
            val next = (i + 1 until original.size).firstNotNullOfOrNull { original[it].timeMs }
            val matches = if (line.timeMs == null) emptyList() else translations.withIndex().filter { (j, cue) ->
                j !in used && cue.timeMs != null && cue.timeMs >= line.timeMs - 350 && (next == null || cue.timeMs < next - 350)
            }
            used.addAll(matches.map { it.index })
            line.copy(translation = matches.joinToString("\n") { it.value.original }.ifBlank { null })
        }
        // Unsynchronised translation cannot safely be aligned; preserve it in its own
        // paragraph instead of silently attaching the wrong Chinese sentence.
        val unmatched = translations.withIndex().filter { it.index !in used }.map { it.value }
        return Lyrics(songId, paired + unmatched.map { LyricLine(original = "", translation = it.original) }, main.language)
    }
    fun parseLrc(value: String): List<LyricLine> {
        val time = Regex("\\[(\\d+):(\\d{2})(?:[.:](\\d{1,3}))?]")
        val offset = Regex("\\[offset:([+-]?\\d+)]").find(value)?.groupValues?.get(1)?.toLongOrNull() ?: 0
        val timed = value.lines().flatMap { row ->
            val text = row.replace(time, "").trim()
            time.findAll(row).map { m ->
                val fraction = m.groupValues[3].padEnd(3, '0').take(3).toLongOrNull() ?: 0
                LyricLine((m.groupValues[1].toLong() * 60_000 + m.groupValues[2].toLong() * 1000 + fraction + offset).coerceAtLeast(0), text)
            }.toList()
        }
        return if (timed.isNotEmpty()) timed.sortedBy { it.timeMs } else value.lines().filter { it.isNotBlank() && !it.startsWith("[") }.map { LyricLine(original = it) }
    }
    fun originalHash(lyrics: Lyrics) = digest(lyrics.lines.joinToString("\n") { "${it.timeMs}:${it.original}" })
}
