package org.enclave.collector

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.health.connect.client.PermissionController
import androidx.lifecycle.Lifecycle
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter

/**
 * The phone app, styled like the laptop window: chat with your laptop as the main screen,
 * "For you" ideas one tap away, and pairing + health data under Settings.
 * Everything read lives in memory only (watch days too), except the time of the last export.
 */
class MainActivity : ComponentActivity() {
    /** The idea a "new idea" notification was tapped for (task 66); the ideas sheet opens on it. */
    private var tappedIdea by mutableStateOf<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.light(android.graphics.Color.TRANSPARENT, android.graphics.Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.light(android.graphics.Color.TRANSPARENT, android.graphics.Color.TRANSPARENT),
        )
        super.onCreate(savedInstanceState)
        // Also opened by Health Connect's "privacy policy" link: Settings explains what is read.
        val fromHealthConnect = intent?.action == "androidx.health.ACTION_SHOW_PERMISSIONS_RATIONALE"
        tappedIdea = intent?.getStringExtra(IdeaNotice.EXTRA_IDEA)
        setContent { EnclaveTheme { App(startInSettings = fromHealthConnect) } }
        WatchLink.start(this)          // task 25c: the Enclave Garmin watch widget, if there is one
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        intent.getStringExtra(IdeaNotice.EXTRA_IDEA)?.let { tappedIdea = it }
    }

    override fun onDestroy() {
        if (isFinishing) {
            WatchLink.stop(this)
            IdeaNotice.clearAll(this)   // the pairing ends with the app: no idea lines left behind
        }
        super.onDestroy()
    }

    @OptIn(ExperimentalMaterial3Api::class)
    @Composable
    private fun App(startInSettings: Boolean) {
        val scope = rememberCoroutineScope()
        val pairer = remember { Pairer() }
        val chat = remember { ChatModel() }
        val ideas = remember { IdeasModel() }
        var inSettings by remember { mutableStateOf(startInSettings) }
        var ideasOpen by remember { mutableStateOf(false) }

        fun lost() {
            pairer.unpair("The laptop locked or forgot this phone. Pair again.")
            ideasOpen = false
            IdeaNotice.clearAll(this@MainActivity)
        }

        // Task 60: share the phone's calendar with the laptop while paired. Asked once, after
        // the first pairing; then sent right away and every 15 minutes while the app is open.
        val calendar = remember { CalendarReader(this@MainActivity) }
        val prefs = remember { getSharedPreferences("collector", MODE_PRIVATE) }
        val askCalendar = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
            if (!ok) CalendarSync.status = "Calendar not shared. You can allow it in Settings → Calendar."
            CalendarSync.allowedTick++
        }
        LaunchedEffect(pairer.paired, CalendarSync.allowedTick) {
            if (!pairer.paired) return@LaunchedEffect
            if (!calendar.allowed()) {
                if (!prefs.getBoolean("asked_calendar", false)) {
                    prefs.edit().putBoolean("asked_calendar", true).apply()
                    askCalendar.launch(CalendarReader.PERMISSION)
                }
                return@LaunchedEffect
            }
            while (pairer.paired && calendar.allowed()) {
                CalendarSync.share(calendar, ::lost)
                delay(CalendarSync.EVERY_MS)
            }
        }

        // Task 25c: days from the Garmin watch widget go on to the laptop while paired
        // (tried again every minute if the laptop is away or locked).
        LaunchedEffect(pairer.paired, WatchLink.waiting) {
            while (pairer.paired && WatchLink.waiting.isNotEmpty()) {
                if (!WatchLink.forward(::lost)) delay(60_000)
            }
        }

        // Keep the ideas fresh while paired (the laptop re-checks every few minutes too), and
        // buzz once for each new idea while the app is in the background (task 66). On screen,
        // the bulb badge already shows it. Stops on unpair or lock; seen ids are memory only.
        val alerts = remember { IdeaAlerts() }
        LaunchedEffect(pairer.paired) {
            if (!pairer.paired) { alerts.forget(); IdeaNotice.clearAll(this@MainActivity); return@LaunchedEffect }
            watchIdeas({ ideas.load(::lost) }, alerts, notify = { idea ->
                if (!lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) IdeaNotice.show(this@MainActivity, idea)
            })
        }

        // Task 66: ask once (Android 13+) whether the phone may buzz, with a plain reason first.
        // Waits until the calendar question is done so two questions don't pile up.
        var askNotices by remember { mutableStateOf(false) }
        val askNoticePermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
        LaunchedEffect(pairer.paired, CalendarSync.allowedTick) {
            if (pairer.paired && prefs.getBoolean("asked_calendar", false) && !prefs.getBoolean("asked_notifications", false) &&
                IdeaNotice.needsAsking(this@MainActivity)) askNotices = true
        }
        if (askNotices) {
            fun answered(yes: Boolean) {
                askNotices = false
                prefs.edit().putBoolean("asked_notifications", true).apply()
                if (yes) askNoticePermission.launch(IdeaNotice.PERMISSION)
            }
            AlertDialog(onDismissRequest = { answered(false) },
                title = { Text("Buzz for new ideas?") },
                text = { Text("When your laptop has a new idea for you, Enclave can show it as a notification. " +
                    "It only comes from your own laptop, and you still say OK in the app.") },
                confirmButton = { TextButton(onClick = { answered(true) }) { Text("Allow") } },
                dismissButton = { TextButton(onClick = { answered(false) }) { Text("Not now") } })
        }

        // Tapped a "new idea" notification: open the ideas sheet on that card.
        LaunchedEffect(tappedIdea, pairer.paired) {
            if (tappedIdea != null && pairer.paired) ideasOpen = true
        }
        BackHandler(enabled = inSettings) { inSettings = false }

        Column(Modifier.fillMaxSize().background(Ui.Bg).windowInsetsPadding(WindowInsets.safeDrawing)) {
            if (inSettings) {
                SettingsScreen(pairer, chat, onBack = { inSettings = false })
            } else {
                TopBar(pairer, ideasCount = ideas.ideas.count { it.canDo && (ideas.notes[it.id] ?: it.done).isEmpty() },
                    onIdeas = { if (pairer.paired) ideasOpen = true }, onSettings = { inSettings = true },
                    onNewChat = { chat.clear() }, canClear = chat.shown.isNotEmpty() && !chat.busy)
                if (pairer.paired) {
                    ChatScreen(chat, ideas, onUnpaired = ::lost, onOpenIdeas = { ideasOpen = true }, modifier = Modifier.weight(1f))
                } else {
                    PairPrompt(pairer, onScan = { pairer.scan(this@MainActivity, scope) },
                        onSettings = { inSettings = true }, modifier = Modifier.weight(1f))
                }
            }
        }

        if (ideasOpen) {
            val sheet = rememberModalBottomSheetState(skipPartiallyExpanded = false)
            ModalBottomSheet(onDismissRequest = { ideasOpen = false; tappedIdea = null }, sheetState = sheet, containerColor = Ui.Bg) {
                IdeasSheet(ideas, onUnpaired = ::lost, focusId = tappedIdea)
            }
        }
    }

    @Composable
    private fun TopBar(pairer: Pairer, ideasCount: Int, onIdeas: () -> Unit, onSettings: () -> Unit,
                       onNewChat: () -> Unit, canClear: Boolean) {
        Row(Modifier.fillMaxWidth().padding(start = 14.dp, end = 6.dp, top = 6.dp, bottom = 6.dp),
            verticalAlignment = Alignment.CenterVertically) {
            AppTile(32.dp)
            Column(Modifier.weight(1f).padding(start = 10.dp)) {
                Text("Enclave", fontSize = 17.sp, fontWeight = FontWeight.SemiBold, color = Ui.Ink)
                StatusPill(pairer.paired, PhoneSession.link?.host)
            }
            if (canClear) IconCircle(onClick = onNewChat, description = "New chat") { plusIcon(it) }
            if (pairer.paired) IconCircle(onClick = onIdeas, description = "For you", badge = ideasCount) { bulbIcon(it) }
            IconCircle(onClick = onSettings, description = "Settings") { gearIcon(it) }
        }
        Box(Modifier.fillMaxWidth().height(1.dp).background(Ui.Line))
    }

    @Composable
    private fun SettingsScreen(pairer: Pairer, chat: ChatModel, onBack: () -> Unit) {
        val scope = rememberCoroutineScope()
        val data = remember { PhoneData(this) }
        val prefs = remember { getSharedPreferences("collector", MODE_PRIVATE) }
        var days by remember { mutableStateOf<List<Day>>(emptyList()) }
        var healthStatus by remember { mutableStateOf("") }
        var lastExport by remember { mutableStateOf(prefs.getString("last_export", null) ?: "never") }
        var granted by remember { mutableStateOf(0) }
        var usage by remember { mutableStateOf(data.hasUsageAccess()) }
        var sending by remember { mutableStateOf(false) }
        val calendar = remember { CalendarReader(this) }
        var calendarOn by remember { mutableStateOf(calendar.allowed()) }
        val askCalendar = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { ok ->
            calendarOn = ok
            if (!ok) CalendarSync.status = "Calendar not shared."
            CalendarSync.allowedTick++
        }
        var showLink by remember { mutableStateOf(false) }
        var pasted by remember { mutableStateOf("") }

        fun refresh() = scope.launch {
            usage = data.hasUsageAccess()
            granted = try { data.grantedHealthPermissions().size } catch (e: Exception) { 0 }
            healthStatus = try {
                days = data.read()
                ""
            } catch (e: Exception) {
                "Could not read: ${e.javaClass.simpleName}"
            }
        }
        val askHealth = rememberLauncherForActivityResult(
            PermissionController.createRequestPermissionResultContract()) { refresh() }
        val save = rememberLauncherForActivityResult(
            ActivityResultContracts.CreateDocument("application/json")) { uri ->
            if (uri == null) return@rememberLauncherForActivityResult
            healthStatus = try {
                contentResolver.openOutputStream(uri)?.use { it.write(ExportJson.build(days).toByteArray()) }
                lastExport = LocalDateTime.now().format(DateTimeFormatter.ofPattern("d MMM HH:mm"))
                prefs.edit().putString("last_export", lastExport).apply()   // a time only, no health data
                "Saved. Put the file in the key's data\\inbox folder."
            } catch (e: Exception) {
                "Could not save: ${e.javaClass.simpleName}"
            }
        }
        fun sendHealth() {
            val link = PhoneSession.link
            val token = PhoneSession.token
            if (link == null || token == null) { pairer.unpair("Pair again to send."); return }
            sending = true
            healthStatus = "Sending to the laptop…"
            scope.launch {
                val result = withContext(Dispatchers.IO) { LaptopLink.health(link, token).send(days) }
                if (result is SendResult.NotPaired) pairer.unpair("The laptop locked or forgot this phone. Pair again.")
                healthStatus = result.message
                sending = false
            }
        }
        LaunchedEffect(Unit) { refresh() }
        // Coming back from Android's Usage access screen: check again.
        LaunchedEffect(Unit) {
            while (true) { delay(2_000); usage = data.hasUsageAccess(); calendarOn = calendar.allowed() }
        }

        Column(Modifier.fillMaxSize()) {
            Row(Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                IconCircle(onClick = onBack, description = "Back") { chevronLeft(it) }
                Text("Settings", fontSize = 17.sp, fontWeight = FontWeight.SemiBold, color = Ui.Ink)
            }
            Box(Modifier.fillMaxWidth().height(1.dp).background(Ui.Line))
            Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {

                SectionLabel("Laptop")
                SettingsGroup {
                    SettingRow("Status", value = if (pairer.paired) "Paired · ${PhoneSession.link?.host ?: ""}" else "Not paired")
                    Hairline()
                    if (pairer.paired) {
                        SettingRow("Unpair", titleColor = Color(0xFFA4241B), onClick = { pairer.unpair() })
                    } else {
                        SettingRow(if (pairer.busy) "Pairing…" else "Scan to pair", titleColor = Ui.Accent,
                            detail = "On the laptop: Settings → Pair phone. Same Wi-Fi.", enabled = !pairer.busy,
                            onClick = { pairer.scan(this@MainActivity, scope) })
                        Hairline()
                        SettingRow("Pair with a link", detail = "If scanning doesn't work, paste the link under the QR.",
                            onClick = { showLink = !showLink })
                        if (showLink) {
                            Row(Modifier.fillMaxWidth().padding(start = 14.dp, end = 14.dp, bottom = 12.dp),
                                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Box(Modifier.weight(1f).clip(RoundedCornerShape(10.dp)).background(Ui.Bg)
                                    .border(1.dp, Ui.Line, RoundedCornerShape(10.dp)).padding(horizontal = 12.dp, vertical = 12.dp)) {
                                    if (pasted.isEmpty()) Text("enclave://pair…", fontSize = 15.sp, color = Ui.Muted)
                                    BasicTextField(pasted, { pasted = it }, singleLine = true,
                                        textStyle = TextStyle(fontSize = 15.sp, color = Ui.Ink), cursorBrush = SolidColor(Ui.Accent),
                                        modifier = Modifier.fillMaxWidth())
                                }
                                PrimaryButton("Pair", onClick = { pairer.pairWith(pasted, scope) },
                                    enabled = !pairer.busy && pasted.isNotBlank())
                            }
                        }
                    }
                }
                if (pairer.status.isNotEmpty()) Text(pairer.status, style = Small, modifier = Modifier.padding(horizontal = 4.dp))
                Text("The pairing lasts until you close this app or lock Enclave. Nothing about it is saved on the phone.",
                    style = Small, modifier = Modifier.padding(horizontal = 4.dp))

                SectionLabel("Health & screen time")
                SettingsGroup {
                    if (!data.healthConnectAvailable()) {
                        SettingRow("Health Connect", detail = "Not installed or needs an update.")
                    } else {
                        SettingRow("Health Connect", detail = "Sleep, steps, resting heart rate, workouts",
                            value = if (granted > 0) "$granted of ${PhoneData.HEALTH_PERMISSIONS.size} allowed" else "Allow",
                            onClick = { askHealth.launch(PhoneData.HEALTH_PERMISSIONS) })
                    }
                    Hairline()
                    SettingRow("Screen time", detail = "Minutes per app (Usage access)", value = if (usage) "On" else "Allow",
                        onClick = { startActivity(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS)) })
                    Hairline()
                    SettingRow(if (sending) "Sending…" else "Send today's health to the laptop", titleColor = Ui.Accent,
                        detail = if (pairer.paired) "Goes straight into Enclave's encrypted memory" else "Pair with the laptop first",
                        enabled = pairer.paired && days.isNotEmpty() && !sending, onClick = { sendHealth() })
                    Hairline()
                    SettingRow("Export to a file", detail = "Last export: $lastExport", enabled = days.isNotEmpty(),
                        onClick = { save.launch(ExportJson.fileName(LocalDate.now().toString())) })
                    Hairline()
                    SettingRow("Read again", onClick = { refresh() })
                }
                if (healthStatus.isNotEmpty()) Text(healthStatus, style = Small, modifier = Modifier.padding(horizontal = 4.dp))
                if (WatchLink.status.isNotEmpty()) Text(WatchLink.status, style = Small, modifier = Modifier.padding(horizontal = 4.dp))

                if (days.isNotEmpty()) {
                    SectionLabel("Last ${PhoneData.DAYS} days on this phone")
                    SettingsGroup {
                        days.sortedByDescending { it.date }.forEachIndexed { i, d ->
                            if (i > 0) Hairline()
                            Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp)) {
                                Text(dayName(d.date), fontSize = 15.sp, color = Ui.Ink, modifier = Modifier.width(92.dp))
                                Text(summary(d), style = Small.copy(fontSize = 14.sp), modifier = Modifier.weight(1f))
                            }
                        }
                    }
                }

                SectionLabel("Calendar")
                SettingsGroup {
                    SettingRow("Share my calendar with the laptop",
                        detail = "Titles and times, yesterday to 2 weeks ahead. Enclave can read them, not change them.",
                        value = if (calendarOn) "On" else "Allow",
                        onClick = {
                            if (calendarOn || (prefs.getBoolean("asked_calendar", false) &&
                                    !shouldShowRequestPermissionRationale(CalendarReader.PERMISSION))) {
                                // already on (to turn off), or Android won't ask again: its own screen
                                startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                                    Uri.fromParts("package", packageName, null)))
                            } else {
                                prefs.edit().putBoolean("asked_calendar", true).apply()
                                askCalendar.launch(CalendarReader.PERMISSION)
                            }
                        })
                    Hairline()
                    SettingRow(if (CalendarSync.busy) "Sharing…" else "Share now", titleColor = Ui.Accent,
                        detail = if (pairer.paired) "Also happens by itself every 15 minutes while this app is open"
                                 else "Pair with the laptop first",
                        enabled = pairer.paired && calendarOn && !CalendarSync.busy,
                        onClick = { scope.launch { CalendarSync.share(calendar) {
                            pairer.unpair("The laptop locked or forgot this phone. Pair again.") } } })
                }
                if (CalendarSync.status.isNotEmpty()) Text(CalendarSync.status, style = Small, modifier = Modifier.padding(horizontal = 4.dp))

                SectionLabel("Chat")
                SettingsGroup {
                    SettingRow("Clear the conversation", enabled = chat.shown.isNotEmpty() && !chat.busy, onClick = { chat.clear() })
                }

                SectionLabel("About")
                SettingsGroup {
                    SettingRow("Version", value = appVersion())
                }
                Text("Enclave reads your phone's data and calendar only while this app is open. It only talks to your own " +
                    "laptop on your Wi-Fi after you pair it. No account, no cloud.",
                    style = Small, modifier = Modifier.padding(horizontal = 4.dp))
                Spacer(Modifier.size(24.dp))
            }
        }
    }

    private fun appVersion(): String = try {
        packageManager.getPackageInfo(packageName, 0).versionName ?: "?"
    } catch (e: Exception) { "?" }

    private fun dayName(date: String): String {
        val d = try { LocalDate.parse(date) } catch (e: Exception) { return date }
        return when (d) {
            LocalDate.now() -> "Today"
            LocalDate.now().minusDays(1) -> "Yesterday"
            else -> d.format(DateTimeFormatter.ofPattern("EEE d MMM"))
        }
    }

    private fun summary(d: Day): String {
        val bits = mutableListOf<String>()
        d.sleepHours?.let { bits += "sleep %.1f h".format(it) }
        d.steps?.let { bits += "$it steps" }
        d.restingHr?.let { bits += "rest HR $it" }
        if (d.workoutMin != null) bits += "${d.workoutType} ${d.workoutMin} min"
        if (d.screenTime.isNotEmpty()) bits += "screen ${d.screenTime.values.sum()} min"
        return bits.joinToString(" · ").ifEmpty { "nothing" }
    }
}
