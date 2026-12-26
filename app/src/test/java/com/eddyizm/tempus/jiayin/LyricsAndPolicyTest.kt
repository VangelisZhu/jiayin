package com.eddyizm.tempus.jiayin

import com.eddyizm.tempus.jiayin.core.*
import org.junit.Assert.*
import org.junit.Test

class LyricsAndPolicyTest {
    @Test fun simultaneousMixedLanguageCuesAreOneSeekTargetInEitherOrder() {
        val track = LyricTrack("xxx", lines = listOf(
            LyricLine(500, "沿着风走"), LyricLine(500, "바람과 함께 Follow me"),
            LyricLine(1000, "夜の空へ Fly high\n飞向夜空"),
            LyricLine(1500, "  "), LyricLine(1500, "One voice"),
            LyricLine(2000, "第一声部"), LyricLine(2000, "第二声部")))
        val lines = LyricsEngine.pair("duet", listOf(track))!!.lines
        assertEquals(listOf(500L, 1000L, 1500L, 2000L), lines.map { it.timeMs })
        assertEquals("바람과 함께 Follow me", lines[0].original)
        assertEquals("沿着风走", lines[0].translation)
        assertEquals("飞向夜空", lines[1].translation)
        assertEquals("One voice", lines[2].original)
        assertEquals("第一声部\n第二声部", lines[3].original)
        assertNull(lines[3].translation)
    }
    @Test fun explicitTranslationWinsAndUntimedLinesAreNeverMerged() {
        val track = LyricTrack("kor", lines = listOf(LyricLine(500, "같이"), LyricLine(500, "함께"),
            LyricLine(null, "A"), LyricLine(null, "B")))
        val tr = LyricTrack("CHI", lines = listOf(LyricLine(500, "一起")))
        val lines = LyricsEngine.pair("test", listOf(tr, track))!!.lines
        assertEquals(listOf("같이\n함께", "A", "B"), lines.map { it.original })
        assertEquals("一起", lines.first().translation)
    }
    @Test fun existingTranslationsAlignByTimeNotIndexAndPreserveUnmatchedText() {
        val main = LyricTrack("eng", lines = listOf(LyricLine(1000, "First"), LyricLine(5000, "Second"), LyricLine(9000, "Third")))
        val translation = LyricTrack("zho", "translation", lines = listOf(LyricLine(1100, "第一句"), LyricLine(2500, "第一句的后半"), LyricLine(9100, "第三句"), LyricLine(null, "无时间的译文")))
        val paired = LyricsEngine.pair("song", listOf(main, translation))!!
        assertEquals("第一句\n第一句的后半", paired.lines[0].translation)
        assertNull(paired.lines[1].translation)
        assertEquals("第三句", paired.lines[2].translation)
        assertEquals("无时间的译文", paired.lines.last().translation)
    }
    @Test fun multilingualLrcKeepsRepeatedTagsFractionalTimesAndOffsets() {
        val result = LyricsEngine.parseLrc("[offset:-100]\n[00:01.5][00:20.050]日本語の歌詞\n[00:08.25]한국어 가사\n[00:12.001]English / 中文")
        assertEquals(listOf(1400L, 8150L, 11901L, 19950L), result.map { it.timeMs })
        assertEquals(result.first().original, result.last().original)
        val first = Lyrics("s", result)
        assertNotEquals(LyricsEngine.originalHash(first), LyricsEngine.originalHash(first.copy(lines = result + LyricLine(original = "new"))))
    }
    @Test fun automaticResumeNeverOverridesUserSleepHeadsetNetworkOrRestore() {
        for (cause in PauseCause.entries) {
            assertFalse(ResumePolicy(false).mayResume(cause))
            assertEquals(cause == PauseCause.FOCUS, ResumePolicy(true).mayResume(cause))
        }
    }
}
