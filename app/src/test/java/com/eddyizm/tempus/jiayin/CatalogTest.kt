package com.eddyizm.tempus.jiayin
import com.eddyizm.tempus.jiayin.core.*
import com.eddyizm.tempus.jiayin.data.JiayinRepository
import com.google.gson.JsonParser
import org.junit.Assert.*
import org.junit.Test

class CatalogTest {
    @Test fun precisionAndEpoch() {
        for (v in listOf("1991", "2024-02", "2024-02-29")) assertEquals(v, CatalogDate.label(CatalogDate.parse(v)))
        assertEquals(0L, CatalogDate.parse("2023-02-29"))
        assertEquals(20000101L, CatalogDate.migrate(946684800000L))
        val t = JiayinRepository.parseTrack(JsonParser.parseString("""{"title":"A","id":"1","year":2021,"originalReleaseDate":{"year":1972},"releaseDate":{"year":2023,"month":3}}""").asJsonObject)
        assertEquals(20230300L, t.releaseDate)
        assertEquals(19720000L, t.originalDate)
    }
    @Test fun absentCreditsPreserveLegacyRows() {
        val t = JiayinRepository.parseTrack(JsonParser.parseString("""{"title":"A","id":"1","artist":"Singer"}""").asJsonObject)
        assertEquals(Track("1", "A", artist = "Singer"), t)
    }
    @Test fun householdRecordingIsDistinctFromWork() {
        val a = Track("1","Together",duration=90,workId="w",sharedRecording="r",genres=listOf("K-Pop","J-pop"))
        assertEquals(1, recordingGroups(listOf(a,a.copy(id="2"))).size)
        assertEquals(2, recordingGroups(listOf(a,a.copy(id="2",sharedRecording="other"))).size)
        assertEquals(listOf("流行"), a.genreFamilies())
        assertEquals(listOf("K-Pop","J-pop"), a.genreNames())
    }
    @Test fun ownedCopiesAndLiveVersions() {
        val t = Track("a", "Song", recordingId = "rec", duration = 123, albumId = "origin", starred = true)
        val songs = listOf(t, t.copy(id = "b", albumId = "best", starred = false), t.copy(id = "c", title = "Song Live", starred = false))
        assertEquals(listOf("c"), DiscoveryEngine.pick(Library(songs), emptyMap(), 42).map { it.id })
        assertNotEquals(albumKey(t.copy(releaseId = "r1")), albumKey(t.copy(releaseId = "r2")))
    }
}
