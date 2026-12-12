package com.eddyizm.tempus.jiayin.core

import java.util.Locale

/** YYYYMMDD, preserving unknown month/day as zero. Never store epochs in these fields. */
object CatalogDate {
    fun parse(value: String): Long {
        if (value.length !in setOf(4, 7, 10)) return 0
        val parts = value.split('-')
        if (parts.size != (value.length - 4) / 3 + 1 ||
            parts.anyIndexedInvalid()) return 0
        val y = parts[0].toInt()
        val m = parts.getOrNull(1)?.toInt() ?: 0
        val d = parts.getOrNull(2)?.toInt() ?: 0
        if (y == 0 || (parts.size > 1 && m !in 1..12)) return 0
        val leap = y % 4 == 0 && (y % 100 != 0 || y % 400 == 0)
        val days = when (m) { 2 -> if (leap) 29 else 28; 4, 6, 9, 11 -> 30; else -> 31 }
        if (parts.size == 3 && d !in 1..days) return 0
        return y * 10000L + m * 100 + d
    }
    private fun List<String>.anyIndexedInvalid() = withIndex().any { (i, part) ->
        part.length != (if (i == 0) 4 else 2) || part.any { it !in '0'..'9' }
    }
    fun label(date: Long): String {
        if (date <= 0) return ""
        val s = date.toString().padStart(8, '0')
        return listOf(s.take(4), s.substring(4,6), s.substring(6,8)).takeWhile { it != "00" }.joinToString("-")
    }
    fun migrate(date: Long): Long {
        if (date in 0..99991231L) return date
        val fmt = java.text.SimpleDateFormat("yyyy-MM-dd", Locale.ROOT)
        fmt.timeZone = java.util.TimeZone.getTimeZone("UTC")
        return parse(fmt.format(java.util.Date(date)))
    }
}

fun Track.qualityLabel() = listOfNotNull(format?.uppercase(Locale.ROOT),
    sampleRate.takeIf { it > 0 }?.let { "$it Hz" }, bitDepth.takeIf { it > 0 }?.let { "$it bit" },
    bitRate.takeIf { it > 0 }?.let { "$it kbps" }).joinToString(" · ")

fun Track.languageLabel(): String = language.orEmpty().split('/', ',', ';').map { it.trim() }.filter { it.isNotBlank() }.joinToString(" / ") {
    when (it.lowercase(Locale.ROOT)) {
        "zh", "zho", "chi" -> "中文"
        "yue" -> "粤语"
        "ko", "kor" -> "韩语"
        "ja", "jpn" -> "日语"
        "en", "eng" -> "英语"
        "zxx" -> "纯音乐"
        else -> it
    }
}

fun Track.genreFamilies(): List<String> = genreNames().map { name ->
    when (name.lowercase(Locale.ROOT).replace("-", "").replace(" ", "")) {
        "pop", "jpop", "kpop", "mandopop", "cantopop", "indiepop", "华语流行", "独立流行", "流行" -> "流行"
        "rock", "indierock", "poprock", "alternativerock", "独立摇滚", "流行摇滚", "摇滚" -> "摇滚"
        "r&b", "rnb", "rhythmandblues" -> "R&B"
        "rap", "hiphop", "说唱" -> "嘻哈"
        "jazz" -> "爵士"
        "classical" -> "古典"
        "folk" -> "民谣"
        "electronic", "edm" -> "电子"
        "soundtrack", "ost" -> "原声音乐"
        else -> name
    }
}.distinct()

fun List<Track>.representatives(excluded: Set<String>): List<Track> =
    recordingGroups(distinctBy { it.id }).mapNotNull { group ->
        if (group.any { it.id in excluded }) null else group.first()
    }
