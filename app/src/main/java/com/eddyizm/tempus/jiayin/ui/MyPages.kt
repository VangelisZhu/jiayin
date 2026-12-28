@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
package com.eddyizm.tempus.jiayin.ui

import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.media3.exoplayer.offline.Download
import androidx.media3.exoplayer.scheduler.Requirements
import com.eddyizm.tempus.App
import com.eddyizm.tempus.R
import com.eddyizm.tempus.jiayin.*
import com.eddyizm.tempus.jiayin.core.*
import com.eddyizm.tempus.jiayin.playback.PlaybackHub
import com.eddyizm.tempus.util.DownloadUtil
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
internal fun com.eddyizm.tempus.jiayin.DownloadInfo.label(waiting: Boolean) = when (state) {
    Download.STATE_COMPLETED -> "已下载"
    Download.STATE_STOPPED -> "继续下载"
    Download.STATE_DOWNLOADING -> progress.toInt().toString() + "%"
    Download.STATE_FAILED -> "重试下载"
    Download.STATE_REMOVING -> "移除中"
    else -> if (waiting) "等待网络" else "排队中"
}
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
internal fun com.eddyizm.tempus.jiayin.DownloadInfo.interactive() =
    state in listOf(Download.STATE_FAILED, Download.STATE_STOPPED, Download.STATE_DOWNLOADING, Download.STATE_QUEUED)

@Composable fun MyPage(ui: HomeState, vm: JiayinViewModel, collection: (MusicList) -> Unit, route: (String) -> Unit, newPlaylist: () -> Unit) {
    LazyColumn {
        item { PageTitle("我的", "留住每一次喜欢") { IconAction(R.drawable.ic_settings, "设置") { route("settings") } } }
        item {
            Row(Modifier.fillMaxWidth().clickable { route("servers") }.padding(24.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(64.dp).background(MaterialTheme.colorScheme.primaryContainer, CircleShape), contentAlignment = Alignment.Center) { Text("家", fontSize = 28.sp, color = MaterialTheme.colorScheme.primary) }
                Column(Modifier.weight(1f).padding(start = 18.dp)) { Text(vm.repo.profiles.find(vm.repo.account)?.name ?: vm.repo.user, fontSize = 22.sp, fontWeight = FontWeight.SemiBold); Text("我的家庭曲库 · ${ui.library.tracks.size} 首", Modifier.padding(top = 8.dp), fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant) }
            }
        }
        item { SheetActionPadded("我喜欢 · ${ui.library.tracks.count { it.starred }} 首", R.drawable.ic_favorite) { collection(MusicList("favorites", "我喜欢", ui.library.tracks.filter { it.starred }.map { it.id })) } }
        if (ui.artists.values.any { it.starred }) item { SectionTitle("收藏的歌手") }
        items(ui.artists.values.filter { it.starred }.sortedBy { it.name }, key = { it.id }) { p ->
            val tracks = ui.index.artists.find { it.id == p.id }?.tracks.orEmpty()
            ListItem(headlineContent = { Text(p.name) }, supportingContent = { Text("${tracks.size} 首") }, modifier = Modifier.clickable { collection(MusicList("artist:${p.id}", p.name, tracks.map { it.id }, tracks.firstOrNull()?.cover.orEmpty())) })
        }
        item { SheetActionPadded("最近听过", R.drawable.ic_timer) { route("history") } }
        item { SheetActionPadded("下载与离线", R.drawable.ic_download) { route("downloads") } }
        item { SectionTitle("我的歌单", "新建", newPlaylist) }
        items(ui.library.playlists, key = { it.id }) { p -> ListItem(headlineContent = { Text(p.name) }, supportingContent = { Text("${p.tracks.size} 首${if (p.pending) " · 等待同步" else ""}") }, leadingContent = { PlaylistCover(p, ui.library.tracks, Modifier.size(58.dp)) }, modifier = Modifier.clickable { collection(p) }) }
        item { SheetActionPadded("曲库整理 · 我的申请", R.drawable.ic_settings) { route("corrections") } }
        item { SheetActionPadded("作品归属 · 个人整理与申请", R.drawable.ic_sort_list) { route("ownership") } }
        item {
            HorizontalDivider(Modifier.padding(horizontal = 24.dp, vertical = 18.dp))
            Text(ui.connection, Modifier.padding(horizontal = 24.dp), fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            SheetActionPadded("连接测试", R.drawable.ic_refresh) { vm.test() }
            if (ui.pending > 0) SheetActionPadded("待同步 · " + ui.pending + " 项", R.drawable.ic_settings) { route("settings") }
        }
    }
}
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable fun SettingsPage(vm: JiayinViewModel, ui: HomeState, theme: String, setTheme: (String) -> Unit, back: () -> Unit, servers: () -> Unit) {
    var audioEffects by remember { mutableStateOf(false) }
    if (audioEffects) AudioEffectsPage(vm) { audioEffects = false }
    val settingsRepo = vm.repo
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val p = settingsRepo.settings
    var apiKey by remember { mutableStateOf("") }
    var storedKey by remember { mutableStateOf(false) }
    var keyBusy by remember { mutableStateOf(false) }
    var showTheme by remember { mutableStateOf(false) }
    var showBitrate by remember { mutableStateOf(false) }
    var clear by remember { mutableStateOf(false) }
    var retryUncertain by remember { mutableStateOf(false) }
    var manager by remember { mutableStateOf(false) }
    var correctionManager by remember { mutableStateOf(false) }
    var managerUrl by remember { mutableStateOf(p.getString("${settingsRepo.account}.manager-url", "").orEmpty()) }
    var managerToken by remember { mutableStateOf("") }
    var managerBusy by remember { mutableStateOf(false) }
    var cacheSize by remember { mutableLongStateOf(0L) }
    var syncDays by remember(settingsRepo.account) { mutableIntStateOf(p.getInt("${settingsRepo.account}.sync-days", 30)) }
    var syncOptions by remember { mutableStateOf(false) }
    val playback by PlaybackHub.state.collectAsState()
    LaunchedEffect(Unit) { withContext(Dispatchers.IO) { storedKey = !settingsRepo.vault.get("${settingsRepo.account}.deepl").isNullOrBlank(); cacheSize = DownloadUtil.getStreamingCacheSize(context) } }
    LazyColumn {
        item { PageTitle("设置", back = back) }
        item { SectionTitle("播放与恢复") }
        item { ListItem(headlineContent = { Text("音效与耳机") }, supportingContent = { Text("自动音色、固定预设、自然耐听与轻度沉浸") }, modifier = Modifier.clickable { audioEffects = true }) }
        item { SettingToggle("被视频打断后自动恢复", "默认关闭。仅恢复被声音打断的音乐，不覆盖主动暂停或耳机断开。", "auto-resume", false, vm) }
        item { VideoRecoverySettings(p) }
        item { PlaybackIssues(settingsRepo, ui.library.tracks) }
        item { SettingToggle("队列结束后推荐续播", "从现有曲库继续挑选；与循环播放独立。", "recommend-autoplay", false, vm) }
        item { ListItem(headlineContent = { Text("蓝牙耳机") }, supportingContent = { Text("断开时暂停；重新连接后由你点播放。") }, leadingContent = { AppIcon(R.drawable.ic_play, "蓝牙播放策略") }) }
        item { TextButton({ context.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${context.packageName}"))) }, Modifier.padding(horizontal = 18.dp)) { Text("打开应用后台与电池设置") } }
        item { SectionTitle("界面与动效") }
        item { SettingToggle("旋转唱片", "暂停时缓停；后台与锁屏不绘制动画。", "rotate", true, vm) }
        item { ListItem(headlineContent = { Text("主题") }, supportingContent = { Text(when (theme) { "dark" -> "深色"; "light" -> "浅色"; else -> "跟随系统" }) }, modifier = Modifier.clickable { showTheme = true }) }
        item { Text("系统关闭动画时，唱片、变色与页面动画也会减弱。", Modifier.padding(horizontal = 24.dp), fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        item { SectionTitle("网络与存储") }
        item { ListItem(headlineContent = { Text("音质") }, supportingContent = { Text("Wi-Fi：原始音质 · 移动网络：${App.getInstance().preferences.getString("max_bitrate_mobile", "256")} kbps") }, modifier = Modifier.clickable { showBitrate = true }) }
        item {
            var wifiOnly by remember { mutableStateOf(App.getInstance().preferences.getBoolean("download_wifi_only", true)) }
            ListItem(headlineContent = { Text("仅在非计费网络下载") }, supportingContent = { Text("通常为 Wi-Fi，关闭后允许使用计费网络。") }, trailingContent = { Switch(wifiOnly, { value -> wifiOnly = value; App.getInstance().preferences.edit().putBoolean("download_wifi_only", value).apply(); DownloadUtil.getDownloadManager(context).requirements = Requirements(if (value) Requirements.NETWORK_UNMETERED else Requirements.NETWORK) }) })
        }
        item { SettingToggle("移动网络预加载", "提前缓冲下一首，关闭可节省流量。", "mobile-preload", true, vm) }
        item { ListItem(headlineContent = { Text("播放缓存 · 2 GB 上限") }, supportingContent = { Text("已用 ${cacheSize / 1024 / 1024} MB；明确下载的音乐单独保留。") }, trailingContent = { TextButton({ scope.launch { withContext(Dispatchers.IO) { val cache = DownloadUtil.getStreamingCacheForPreload(context); cache.keys.toList().forEach { cache.removeResource(it) } }; cacheSize = 0; vm.message("播放缓存已清空") } }, enabled = !playback.playing) { Text("清空") } }) }
        item { SectionTitle("双语歌词 / DeepL") }
        item { SettingToggle("乱码歌词自动联网修复", "开启后，仅发现乱码时向 LRCLIB 发送歌名与歌手。关闭后仍可手动匹配；不改动服务器歌词。", "auto-repair-lyrics", false, vm) }
        item { Text("已有原词与译词会优先使用。手动翻译会把当前歌曲的原词发送给 DeepL，使用你自己的额度；密钥由 Android Keystore 加密保存。", Modifier.padding(horizontal = 24.dp), fontSize = 12.sp, lineHeight = 20.sp, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        item { OutlinedTextField(apiKey, { apiKey = it }, Modifier.fillMaxWidth().padding(horizontal = 24.dp, vertical = 12.dp), label = { Text(if (storedKey) "已保存密钥，填写可替换" else "DeepL API 密钥") }, singleLine = true, visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation()) }
        item { SettingToggle("使用 DeepL API Free", "付费 API Pro 账户请关闭此项。", "deepl-free", true, vm) }
        item { Row(Modifier.padding(horizontal = 24.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Button({ keyBusy = true; scope.launch { try { withContext(Dispatchers.IO) { settingsRepo.vault.put("${settingsRepo.account}.deepl", apiKey.trim()) }; apiKey = ""; storedKey = true; vm.message("翻译密钥已保存") } finally { keyBusy = false } } }, enabled = apiKey.isNotBlank() && !keyBusy) { Text("保存密钥") }
            TextButton({ settingsRepo.vault.remove("${settingsRepo.account}.deepl"); storedKey = false; apiKey = "" }) { Text("移除") }
        } }
        item { SectionTitle("连接与数据") }
        item { ListItem(headlineContent = { Text("音乐服务器 · 切换与退出") }, supportingContent = { Text("${settingsRepo.profiles.find(settingsRepo.account)?.name.orEmpty()} · ${settingsRepo.user}\n${ui.connection}", fontSize = 12.sp) }, modifier = Modifier.clickable(onClick = servers)) }
        item { ListItem(headlineContent = { Text("NAS 曲库管理 · 共享分类") }, supportingContent = { Text(if (managerUrl.isBlank()) "可选连接；普通 OpenSubsonic 播放不需要" else "已配置 · 只读取当前账户的已核对分类") }, modifier = Modifier.clickable { manager = true }) }
        item { ListItem(headlineContent = { Text("资料纠正 · 账户权限与申请") }, supportingContent = { Text("连接配套后台，按当前音乐账户授权") }, modifier = Modifier.clickable { correctionManager = true }) }
        item { Row(Modifier.padding(horizontal = 24.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) { OutlinedButton({ vm.test() }) { Text("测试连接") }; OutlinedButton({ vm.sync() }, enabled = !ui.syncing && !settingsRepo.offline) { Text(if (ui.syncing) "正在更新…" else "立即更新曲库") } } }
        item { ListItem(headlineContent = { Text("自动更新曲库") }, supportingContent = { Text(if (syncDays == 0) "仅手动" else "每 $syncDays 天 · 到期后联网打开时更新") }, modifier = Modifier.clickable { syncOptions = true }) }
        item {
            val last = ui.library.syncedAt
            val formatter = remember { java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", java.util.Locale.getDefault()) }
            val next = last + syncDays * 86_400_000L
            Text("最近成功更新：${if (last > 0) formatter.format(java.util.Date(last)) else "尚未完成"}\n下次自动更新：${when { syncDays == 0 && last > 0 -> "仅手动"; last <= 0 || next <= System.currentTimeMillis() -> "已到期，联网打开后更新"; else -> formatter.format(java.util.Date(next)) }}\n${if (ui.syncing || ui.status.startsWith("更新失败")) ui.status else "仅更新手机曲库索引，不触发 NAS 文件扫描"}", Modifier.padding(horizontal = 24.dp, vertical = 8.dp), fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        items(ui.library.playlists.filter { it.syncError != null || it.pending }) { pending ->
            ListItem(headlineContent = { Text(pending.name) }, supportingContent = { Text(pending.syncError ?: "歌单已保存到本机，等待同步") })
        }
        item { ListItem(headlineContent = { Text("待同步操作") }, supportingContent = { Text("${ui.pending} 项${if (ui.uncertain > 0) "；其中 ${ui.uncertain} 项新建歌单结果待核对" else "；网络恢复后自动重试，也可单独重试。"}") }, trailingContent = { if (ui.uncertain > 0) TextButton({ retryUncertain = true }) { Text("核对") } else if (ui.pending > 0) TextButton({ vm.retryPending() }, enabled = !settingsRepo.offline) { Text("重试") } }) }
        item { TextButton({ clear = true }, Modifier.padding(horizontal = 18.dp)) { Text("清空收听记录与推荐偏好") } }
        item { Text("开源许可：GPL-3.0。家音基于 Tempus v4.30.0；完整源码和第三方许可随安装包提供。", Modifier.padding(24.dp), fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant) }
    }
    if (syncOptions) AlertDialog(onDismissRequest = { syncOptions = false }, title = { Text("自动更新曲库") }, text = {
        Column { listOf(30 to "每 30 天", 14 to "每 14 天", 0 to "仅手动").forEach { (days, label) ->
            Row(Modifier.fillMaxWidth().clickable { syncDays = days; p.edit().putInt("${settingsRepo.account}.sync-days", days).apply(); syncOptions = false }.padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) { RadioButton(syncDays == days, null); Text(label) }
        } }
    }, confirmButton = { TextButton({ syncOptions = false }) { Text("取消") } })
    if (correctionManager) CorrectionPage(vm, CorrectionTarget()) { correctionManager = false }
    if (manager) AlertDialog(onDismissRequest = { if (!managerBusy) manager = false }, title = { Text("连接 NAS 曲库管理") }, text = {
        Column(Modifier.verticalScroll(rememberScrollState())) {
            Text("在网页后台生成只读连接码。后台绑定的音乐服务器地址和账户必须与当前账户一致。密钥按账户加密保存，退出账户后需重新配置。", fontSize = 12.sp)
            OutlinedTextField(managerUrl, { managerUrl = it }, label = { Text("后台地址") }, placeholder = { Text("https://manager.example.com") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(managerToken, { managerToken = it }, label = { Text("只读连接码，留空使用已保存的码") }, visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(), singleLine = true, modifier = Modifier.fillMaxWidth())
            TextButton({ p.edit().remove("${settingsRepo.account}.manager-url").apply(); settingsRepo.vault.remove("${settingsRepo.account}.manager-read"); managerUrl = ""; managerToken = ""; manager = false; vm.message("已断开，下次同步恢复音乐服务器信息") }, enabled = !managerBusy) { Text("断开曲库管理") }
        }
    }, confirmButton = { TextButton({ managerBusy = true; scope.launch {
        try {
            val address = managerUrl.trim().trimEnd('/')
            val token = managerToken.trim().ifBlank { settingsRepo.vault.get("${settingsRepo.account}.manager-read").orEmpty() }
            require(address.isNotBlank() && token.isNotBlank()) { "请填写后台地址和只读连接码" }
            withContext(Dispatchers.IO) { com.eddyizm.tempus.jiayin.data.ManagerMetadata(settingsRepo).load(emptyList(), address, token) }
            check(settingsRepo.currentSession()) { "账户已切换" }
            p.edit().putString("${settingsRepo.account}.manager-url", address).apply(); settingsRepo.vault.put("${settingsRepo.account}.manager-read", token)
            managerUrl = address; managerToken = ""; manager = false; vm.message("连接成功，正在同步共享分类"); vm.sync()
        } catch (e: Exception) { vm.message(e.message ?: "连接失败") } finally { managerBusy = false }
    } }, enabled = !managerBusy) { Text(if (managerBusy) "验证中" else "验证并保存") } }, dismissButton = { TextButton({ manager = false }, enabled = !managerBusy) { Text("取消") } })
    if (retryUncertain) AlertDialog(onDismissRequest = { retryUncertain = false }, title = { Text("核对新建歌单") }, text = { Text("此前的新建歌单请求结果未确认。先同步曲库，家音会核对并找回已创建的歌单。请在服务器确认这些歌单不存在后，再重新提交，避免重复创建。") }, confirmButton = { TextButton({ retryUncertain = false; vm.retryUncertainPlaylists() }) { Text("确认不存在，重新提交") } }, dismissButton = { TextButton({ retryUncertain = false; vm.sync() }) { Text("先同步核对") } })
    if (showTheme) AlertDialog(onDismissRequest = { showTheme = false }, title = { Text("主题") }, text = { Column { listOf("system" to "跟随系统", "light" to "浅色", "dark" to "深色").forEach { (id, title) -> TextButton({ p.edit().putString("theme", id).apply(); setTheme(id); showTheme = false }) { Text(title) } } } }, confirmButton = { TextButton({ showTheme = false }) { Text("返回") } })
    if (showBitrate) AlertDialog(onDismissRequest = { showBitrate = false }, title = { Text("移动网络音质") }, text = { Column { listOf(128, 192, 256, 320).forEach { value -> TextButton({ App.getInstance().preferences.edit().putString("max_bitrate_mobile", value.toString()).apply(); showBitrate = false; vm.message("音质将在下一次起播时生效") }) { Text("$value kbps") } } } }, confirmButton = { TextButton({ showBitrate = false }) { Text("返回") } })
    if (clear) AlertDialog(onDismissRequest = { clear = false }, title = { Text("清空收听偏好？") }, text = { Text("会重置本账户的收听记录与“不喜欢”反馈。收藏、歌单和下载保留。") }, confirmButton = { TextButton({ vm.clearHistory(); clear = false }) { Text("清空") } }, dismissButton = { TextButton({ clear = false }) { Text("取消") } })
}
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable fun SettingToggle(title: String, subtitle: String, key: String, default: Boolean, vm: JiayinViewModel) {
    val preferences = vm.repo.settings
    var checked by remember(preferences, key) { mutableStateOf(preferences.getBoolean(key, default)) }
    DisposableEffect(preferences, key) {
        val listener = android.content.SharedPreferences.OnSharedPreferenceChangeListener { _, changed -> if (changed == key) checked = preferences.getBoolean(key, default) }
        preferences.registerOnSharedPreferenceChangeListener(listener)
        onDispose { preferences.unregisterOnSharedPreferenceChangeListener(listener) }
    }
    ListItem(headlineContent = { Text(title) }, supportingContent = { Text(subtitle, fontSize = 12.sp) }, trailingContent = { Switch(checked, { checked = it; vm.repo.settings.edit().putBoolean(key, it).apply() }) })
}
@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable fun DownloadsPage(ui: HomeState, vm: JiayinViewModel, menu: (Track) -> Unit, back: () -> Unit) {
    val byId = remember(ui.library.tracks) { ui.library.tracks.associateBy { it.id } }
    fun legacy(d: DownloadInfo) = !d.compatible && byId[d.trackId]?.let(PlaybackCompatibility::needsMp3) == true
    val downloaded = ui.downloads.filter { it.state == Download.STATE_COMPLETED && !legacy(it) }
    var remove by remember { mutableStateOf<Set<String>?>(null) }
    var selecting by remember { mutableStateOf(false) }
    var selected by remember { mutableStateOf(emptySet<String>()) }
    LaunchedEffect(ui.downloads.map { it.id }) { selected = selected.intersect(ui.downloads.map { it.id }.toSet()) }
    AdaptiveBrowserPage(header = {
        PageTitle("下载与离线", "${downloaded.size} 首已下载 · ${ui.downloads.sumOf { it.bytes } / 1024 / 1024} MB", back)
        FlowRow(Modifier.padding(horizontal = LocalPhoneLayout.current.gutter), horizontalArrangement = Arrangement.spacedBy(12.dp)) { Button({ vm.start(downloaded.mapNotNull { byId[it.trackId] }, source = "已下载") }) { Text("离线播放") }; OutlinedButton({ vm.start(downloaded.mapNotNull { byId[it.trackId] }, true, "下载随机") }) { AppIcon(R.drawable.ic_shuffle, "随机"); Text("随机播放") } }
        FlowRow(Modifier.fillMaxWidth().padding(horizontal = 16.dp)) {
            TextButton({ vm.pauseAllDownloads(true) }, enabled = ui.downloads.any { it.state == Download.STATE_DOWNLOADING || it.state == Download.STATE_QUEUED }) { Text("全部暂停") }
            TextButton({ vm.pauseAllDownloads(false) }, enabled = ui.downloads.any { it.state == Download.STATE_STOPPED }) { Text("全部继续") }
            TextButton({ selecting = !selecting; selected = emptySet() }) { Text(if (selecting) "取消选择" else "批量管理") }
        }
        if (selecting) FlowRow(Modifier.fillMaxWidth().padding(horizontal = 16.dp)) {
            TextButton({ selected = ui.downloads.map { it.id }.toSet() }) { Text("全选") }
            TextButton({ selected = emptySet() }) { Text("清空选择") }
            TextButton({ remove = selected.toSet() }, enabled = selected.isNotEmpty()) { Text("删除所选 ${selected.size}") }
            TextButton({ remove = ui.downloads.map { it.id }.toSet() }, enabled = ui.downloads.isNotEmpty()) { Text("删除全部") }
        }
    }, content = {
        LazyColumn(Modifier.fillMaxSize()) {
        item { Text("已下载音乐和缓存歌词可离线使用。WMA、APE 新下载使用 MP3 转码，旧原件请先移除本机下载再下载。", Modifier.padding(24.dp), fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant) }
        if (ui.downloads.isEmpty()) item { EmptyState("让音乐陪你离线", "在歌曲菜单或歌单页面点下载。") }
        items(ui.downloads, key = { it.id }) { d ->
            val t = byId[d.trackId]
            Column {
                Row(Modifier.fillMaxWidth().padding(start = 24.dp, end = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                    if (selecting) Checkbox(d.id in selected, { selected = if (d.id in selected) selected - d.id else selected + d.id })
                    Cover(t?.cover.orEmpty(), Modifier.size(48.dp), 10)
                    Column(Modifier.weight(1f).clickable { if (selecting) selected = if (d.id in selected) selected - d.id else selected + d.id
                        else if (d.state == Download.STATE_COMPLETED && t != null && !legacy(d)) { val playable = downloaded.mapNotNull { byId[it.trackId] }; vm.start(playable, source = "已下载", index = playable.indexOfFirst { it.id == t.id }) } }.padding(horizontal = 12.dp, vertical = 16.dp)) {
                        Text(t?.title ?: d.id, maxLines = 1, fontSize = 14.sp)
                        Text(when (d.state) { Download.STATE_COMPLETED -> when {
                            legacy(d) -> "旧格式 · 移除此下载后重新下载兼容版"
                            d.compatible -> "兼容版 MP3 · ${d.bytes / 1024 / 1024} MB"
                            else -> "已下载 · ${d.bytes / 1024 / 1024} MB"
                        }; Download.STATE_DOWNLOADING -> "下载中 ${d.progress.toInt()}%"; Download.STATE_FAILED -> "下载失败，点重试"; Download.STATE_STOPPED -> "已暂停"; Download.STATE_REMOVING -> "正在移除"; else -> if (ui.waitingNetwork) "等待符合条件的网络" else "排队中" }, Modifier.padding(top = 5.dp), fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    if (d.state == Download.STATE_FAILED) TextButton({ if (t != null) vm.download(listOf(t)) }) { Text("重试") }
                    else if (d.interactive()) IconAction(if (d.state == Download.STATE_STOPPED) R.drawable.ic_play else R.drawable.ic_pause, "暂停或继续下载") { vm.pauseDownload(d.id, d.state != Download.STATE_STOPPED) }
                    IconAction(R.drawable.ic_close, "取消或删除下载") { remove = setOf(d.id) }
                }
                if (d.state == Download.STATE_DOWNLOADING) LinearProgressIndicator(progress = { d.progress / 100f }, modifier = Modifier.fillMaxWidth().padding(start = 84.dp, end = 24.dp))
            }
        }
    }
    })
    remove?.let { ids -> AlertDialog(onDismissRequest = { remove = null }, title = { Text("移除 ${ids.size} 首下载？") }, text = { Text("移除手机上的下载，NAS 原文件会保留。") }, confirmButton = { TextButton({ vm.removeDownloads(ids); selected = selected - ids; remove = null }) { Text("移除") } }, dismissButton = { TextButton({ remove = null }) { Text("取消") } }) }
}
