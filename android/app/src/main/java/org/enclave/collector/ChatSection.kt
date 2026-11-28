package org.enclave.collector

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.time.LocalTime

/**
 * The conversation with the paired laptop (task 51a), kept in memory only: closing the app
 * clears it. Lives outside the screen so switching to Settings and back keeps the chat.
 */
class ChatModel {
    private val log = ChatLog()
    val shown = mutableStateListOf<ChatMessage>()
    var note by mutableStateOf("")
    var busy by mutableStateOf(false)
    var card by mutableStateOf<AllowCard?>(null)   // the laptop asks before it acts (51b)

    private fun refresh() { shown.clear(); shown.addAll(log.messages); note = log.note }

    fun send(text: String, scope: CoroutineScope, onUnpaired: () -> Unit) {
        val link = PhoneSession.link
        val token = PhoneSession.token
        if (text.isBlank() || busy) return
        if (link == null || token == null) { onUnpaired(); return }
        busy = true
        log.ask(text.trim())
        card = null
        refresh()
        scope.launch {
            val end = withContext(Dispatchers.IO) {
                LaptopLink.chat(link, token).send(text.trim()) { ev ->
                    scope.launch(Dispatchers.Main) { AllowCard.from(ev)?.let { card = it }; log.apply(ev); refresh() }
                }
            }
            withContext(Dispatchers.Main) {
                if (end !is ChatEnd.Finished) log.fail(end.message)
                else if (log.messages.lastOrNull()?.streaming == true) log.fail("The laptop stopped answering.")
                refresh()
                busy = false
                if (end is ChatEnd.NotPaired) { PhoneSession.end(); onUnpaired() }
            }
        }
    }

    fun clear() { if (!busy) { log.messages.clear(); log.note = ""; card = null; refresh() } }
}

/** Main screen once paired: the chat, with the laptop's ideas on the empty start screen. */
@Composable
fun ChatScreen(chat: ChatModel, ideas: IdeasModel, onUnpaired: () -> Unit, onOpenIdeas: () -> Unit,
               modifier: Modifier = Modifier) {
    val scope = rememberCoroutineScope()
    var input by remember { mutableStateOf("") }
    val list = rememberLazyListState()
    val count = chat.shown.size + (if (chat.card != null) 1 else 0) + (if (chat.note.isNotEmpty()) 1 else 0)
    LaunchedEffect(count, chat.shown.lastOrNull()?.text?.length) {
        if (count > 0) list.scrollToItem(count - 1)
    }

    Column(modifier.fillMaxSize()) {
        if (chat.shown.isEmpty()) {
            StartScreen(ideas, onUnpaired, onOpenIdeas, onPick = { input = it }, modifier = Modifier.weight(1f))
        } else {
            LazyColumn(Modifier.weight(1f).fillMaxWidth(), state = list,
                contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp)) {
                items(chat.shown) { m -> MessageView(m) }
                if (chat.note.isNotEmpty()) item { Text(chat.note, style = Small) }
                chat.card?.let { c -> item { AllowCardView(c) } }
            }
        }
        InputBar(input, onChange = { input = it }, enabled = !chat.busy, onSend = {
            val t = input
            input = ""
            chat.send(t, scope, onUnpaired)
        })
    }
}

@Composable
private fun StartScreen(ideas: IdeasModel, onUnpaired: () -> Unit, onOpenIdeas: () -> Unit,
                        onPick: (String) -> Unit, modifier: Modifier) {
    val scope = rememberCoroutineScope()
    LazyColumn(modifier.fillMaxWidth(), contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item {
            Column(Modifier.fillMaxWidth().padding(top = 28.dp, bottom = 8.dp),
                horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(10.dp)) {
                AppTile(48.dp)
                Text(greeting(), fontSize = 26.sp, fontWeight = FontWeight.SemiBold, color = Ui.Ink)
                Text("Ask anything. Your laptop answers — nothing is kept on this phone.",
                    style = Small.copy(fontSize = 14.sp), modifier = Modifier.padding(horizontal = 24.dp))
            }
        }
        val top = ideas.ideas.take(3)
        if (top.isNotEmpty() || ideas.done.isNotEmpty()) {
            item {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("FOR YOU", style = Label, modifier = Modifier.weight(1f).padding(start = 4.dp))
                    if (ideas.ideas.size > 3 || ideas.done.isNotEmpty())
                        Text("See all", color = Ui.Accent, fontSize = 14.sp, modifier = Modifier.clickable(onClick = onOpenIdeas).padding(4.dp))
                }
            }
            items(top, key = { it.id }) { idea -> IdeaCard(idea, ideas, scope, onUnpaired) }
        } else {
            item {
                Text("Try asking", style = Label, modifier = Modifier.padding(start = 4.dp, top = 8.dp))
            }
            items(listOf("What's on my calendar today?", "How did I sleep last night?", "How long have I been working?")) { q ->
                Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Ui.Panel)
                    .border(1.dp, Ui.Line, RoundedCornerShape(12.dp)).clickable { onPick(q) }
                    .padding(horizontal = 14.dp, vertical = 12.dp)) {
                    Text(q, fontSize = 15.sp, color = Ui.Ink2)
                }
            }
        }
    }
}

private fun greeting(): String {
    val h = LocalTime.now().hour
    return when { h < 5 -> "Good night"; h < 12 -> "Good morning"; h < 18 -> "Good afternoon"; else -> "Good evening" }
}

/** You: tinted bubble on the right. Enclave: plain text on the left, like the laptop window. */
@Composable
private fun MessageView(m: ChatMessage) {
    if (m.fromMe) {
        Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.CenterEnd) {
            Text(m.text, fontSize = 16.sp, lineHeight = 22.sp, color = Ui.Ink,
                modifier = Modifier.widthIn(max = 300.dp).clip(RoundedCornerShape(18.dp, 18.dp, 4.dp, 18.dp))
                    .background(Ui.Tint).padding(horizontal = 14.dp, vertical = 9.dp))
        }
    } else {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            when {
                m.streaming && m.text.isEmpty() -> Text("Thinking…", style = Small)
                else -> Text(rich(m.text + if (m.streaming) " ▍" else ""), fontSize = 16.sp, lineHeight = 23.sp, color = Ui.Ink)
            }
            if (m.meta.isNotEmpty()) Text(m.meta, style = Small.copy(fontSize = 12.sp))
        }
    }
}

/** **bold** and "- " / "* " bullets, the small bit of Markdown the laptop's model writes. */
fun rich(text: String): AnnotatedString = buildAnnotatedString {
    text.lines().forEachIndexed { i, raw ->
        if (i > 0) append("\n")
        val line = if (raw.trimStart().startsWith("- ") || raw.trimStart().startsWith("* "))
            "•  " + raw.trimStart().drop(2) else raw.replace(Regex("^#{1,4} "), "")
        val bold = raw.startsWith("#")
        val parts = line.split("**")
        parts.forEachIndexed { j, p ->
            if (j % 2 == 1 || bold) { pushStyle(SpanStyle(fontWeight = FontWeight.SemiBold)); append(p); pop() } else append(p)
        }
    }
}

@Composable
private fun InputBar(value: String, onChange: (String) -> Unit, enabled: Boolean, onSend: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().background(Ui.Bg).padding(start = 12.dp, end = 12.dp, top = 6.dp, bottom = 10.dp),
        verticalAlignment = Alignment.Bottom,
    ) {
        Row(
            Modifier.weight(1f).heightIn(min = 48.dp).clip(RoundedCornerShape(24.dp)).background(Ui.Panel)
                .border(1.dp, Ui.Line, RoundedCornerShape(24.dp)).padding(start = 16.dp, end = 5.dp, top = 5.dp, bottom = 5.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(Modifier.weight(1f).padding(vertical = 8.dp)) {
                if (value.isEmpty()) Text(if (enabled) "Message Enclave" else "Enclave is answering…", fontSize = 16.sp, color = Ui.Muted)
                BasicTextField(value = value, onValueChange = onChange, enabled = enabled, maxLines = 5,
                    textStyle = TextStyle(fontSize = 16.sp, color = Ui.Ink), cursorBrush = SolidColor(Ui.Accent),
                    modifier = Modifier.fillMaxWidth())
            }
            val canSend = enabled && value.isNotBlank()
            Box(Modifier.size(38.dp).clip(CircleShape).background(if (canSend) Ui.Accent else Ui.Seg)
                .clickable(enabled = canSend, onClickLabel = "Send", onClick = onSend),
                contentAlignment = Alignment.Center) {
                Canvas(Modifier.size(16.dp)) { arrowUp(if (canSend) Color.White else Ui.Line2) }
            }
        }
    }
}
