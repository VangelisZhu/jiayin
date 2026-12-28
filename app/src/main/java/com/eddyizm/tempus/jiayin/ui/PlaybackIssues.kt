package com.eddyizm.tempus.jiayin.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.eddyizm.tempus.jiayin.core.*
import com.eddyizm.tempus.jiayin.data.JiayinRepository
import com.eddyizm.tempus.jiayin.data.ManagerCorrections
import com.google.gson.JsonObject
import kotlinx.coroutines.*
import java.text.DateFormat
import java.util.Date

@Composable
internal fun PlaybackIssues(repo: JiayinRepository, tracks: List<Track>) = key(repo) {
    var open by remember { mutableStateOf(false) }
    ListItem(headlineContent = { Text("播放异常记录") },
        supportingContent = { Text("当前账户最近 50 次 · 仅保存在本机，可逐条提交") },
        modifier = Modifier.clickable { open = true })
    if (open) {
        val scope = rememberCoroutineScope()
        val catalog = remember(tracks) { tracks.associateBy { it.id } }
        var history by remember { mutableStateOf<IncidentHistory?>(null) }
        var busy by remember { mutableStateOf(false) }
        var feedback by remember { mutableStateOf("") }
        var sent by remember { mutableStateOf(emptySet<String>()) }
        LaunchedEffect(repo) { history = withContext(Dispatchers.IO) { repo.incidents() } }
        AlertDialog(onDismissRequest = { open = false }, title = { Text("播放异常记录") }, text = {
            Column {
                Text("提交仅发送歌曲 ID、位置、错误类型、来源和处理方式给已配对的管理后台。")
                if (feedback.isNotEmpty()) Text(feedback, color = MaterialTheme.colorScheme.primary)
                LazyColumn(Modifier.heightIn(max = 360.dp)) {
                    if (history?.items.isNullOrEmpty()) item { Text(if (history == null) "正在读取…" else "暂无记录") }
                    items(history?.items.orEmpty(), key = { it.id }) { e ->
                        val song = catalog[e.song]
                        val reason = when (e.category) {
                            "decode" -> "解码异常"
                            "network" -> "网络中断"
                            "stall" -> "持续缓冲"
                            else -> "播放失败"
                        }
                        val step = when (e.action) {
                            "end" -> "末尾保护"
                            "fallback" -> "尝试兼容转码"
                            "retry" -> "尝试重连"
                            else -> "停止"
                        }
                        val source = when (e.source) { "download" -> "下载"; "transcode" -> "转码"; else -> "原始流" }
                        Column(Modifier.padding(top = 14.dp)) {
                            Text(song?.let { "${it.title} · ${it.artist}" } ?: "曲库中已无此歌曲")
                            Text("${DateFormat.getDateTimeInstance(3, 3).format(Date(e.time))} · ${e.position / 1000} 秒")
                            Text("$source · $reason · $step")
                            TextButton(enabled = !busy && e.id !in sent && song != null, onClick = {
                                busy = true
                                scope.launch {
                                    try {
                                        ManagerCorrections(repo).request("playback-issues", JsonObject().apply {
                                            addProperty("song", e.song); addProperty("category", e.category)
                                            addProperty("source", e.source); addProperty("position", e.position)
                                            addProperty("action", e.action)
                                        })
                                        sent = sent + e.id; feedback = "已提交到曲库健康检查"
                                    } catch (e: CancellationException) { throw e }
                                    catch (_: Exception) { feedback = "未提交，请确认联网、后台版本和成员权限" }
                                    finally { busy = false }
                                }
                            }) { Text(if (e.id in sent) "已提交" else "提交此条到后台") }
                            HorizontalDivider()
                        }
                    }
                }
            }
        }, confirmButton = { TextButton({ open = false }) { Text("关闭") } },
            dismissButton = { TextButton(enabled = !busy && !history?.items.isNullOrEmpty(), onClick = {
                busy = true
                scope.launch {
                    try {
                        withContext(Dispatchers.IO) { repo.clearIncidents() }
                        history = IncidentHistory(); feedback = "已清空本机记录"
                    } catch (e: CancellationException) { throw e }
                    catch (_: Exception) { feedback = "清空失败，请重试" }
                    finally { busy = false }
                }
            }) { Text("清空本机") } })
    }
}
