package org.enclave.collector

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * "For you" ideas from the laptop (task 51b) and "Done for you" (task 55). Held outside the
 * screens so the start screen and the ideas sheet show the same list.
 */
class IdeasModel {
    val ideas = mutableStateListOf<Idea>()
    val done = mutableStateListOf<DoneLine>()
    val notes = mutableStateMapOf<String, String>()    // idea id -> "Working…", "Done", ...
    val cards = mutableStateMapOf<String, AllowCard>() // idea id -> its open Allow card
    var status by mutableStateOf("Looking at your day…")
    var busy by mutableStateOf(false)

    /** Fetches the ideas and shows them. Unpaired or locked laptop -> the pairing ends here too. */
    suspend fun load(onUnpaired: () -> Unit): IdeasEnd {
        val link = PhoneSession.link
        val token = PhoneSession.token
        if (link == null || token == null) { onUnpaired(); return IdeasEnd.NotPaired() }
        val end = withContext(Dispatchers.IO) { LaptopLink.ideas(link, token).ideas() }
        when (end) {
            is IdeasEnd.Got -> {
                ideas.clear(); ideas.addAll(end.ideas)
                done.clear(); done.addAll(end.doneForYou)
                status = when { !end.ready -> "Looking at your day…"; end.ideas.isEmpty() -> "Nothing needs you right now."; else -> "" }
            }
            is IdeasEnd.NotPaired, is IdeasEnd.Locked -> { PhoneSession.end(); onUnpaired() }
            else -> status = end.message
        }
        return end
    }

    /** Runs exactly the action the laptop prepared; if it asks first, its Allow card shows here. */
    fun doIt(idea: Idea, scope: CoroutineScope, onUnpaired: () -> Unit) {
        val link = PhoneSession.link ?: return
        val token = PhoneSession.token ?: return
        if (busy) return
        busy = true
        notes[idea.id] = "Working…"
        scope.launch {
            val end = withContext(Dispatchers.IO) {
                LaptopLink.ideas(link, token).doIt(idea.id) { ev ->
                    scope.launch(Dispatchers.Main) {
                        AllowCard.from(ev)?.let { cards[idea.id] = it; notes[idea.id] = "Waiting for your OK…" }
                        when (ev["type"]) {
                            "done" -> notes[idea.id] = if (ev["ok"] == true) "Done" else "Not done"
                            "error" -> notes[idea.id] = ev["message"] as? String ?: "Something went wrong on the laptop."
                        }
                    }
                }
            }
            if (end !is ChatEnd.Finished) notes[idea.id] = end.message
            busy = false
            if (end is ChatEnd.NotPaired) { PhoneSession.end(); onUnpaired(); return@launch }
            load(onUnpaired)
        }
    }
}

/** One idea, styled like the laptop's "For you" cards: kind label, the sentence, Do it. */
@Composable
fun IdeaCard(idea: Idea, model: IdeasModel, scope: CoroutineScope, onUnpaired: () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        CardBox {
            Text(idea.label.uppercase(), style = Label.copy(color = Ui.Accent))
            Text(idea.text, fontSize = 15.sp, lineHeight = 21.sp, color = Ui.Ink)
            val note = model.notes[idea.id] ?: idea.done
            when {
                note.isNotEmpty() -> Row(verticalAlignment = Alignment.CenterVertically) {
                    val good = note == "Done" || note.startsWith("Done")
                    Text(note, fontSize = 13.sp, fontWeight = FontWeight.Medium,
                        color = if (good) Ui.Good else Ui.Muted,
                        modifier = Modifier.clip(RoundedCornerShape(6.dp)).background(if (good) Ui.GoodBg else Ui.Seg)
                            .padding(horizontal = 8.dp, vertical = 3.dp))
                }
                idea.canDo -> PrimaryButton("Do it", onClick = { model.doIt(idea, scope, onUnpaired) }, enabled = !model.busy)
            }
        }
        model.cards[idea.id]?.let { AllowCardView(it) }
    }
}

/** Everything in the ideas sheet: Done for you, then all ideas, then Refresh. */
@Composable
fun IdeasSheet(model: IdeasModel, onUnpaired: () -> Unit, focusId: String? = null) {
    val scope = rememberCoroutineScope()
    val list = rememberLazyListState()
    // Opened from a "new idea" notification (task 66): scroll to that card.
    LaunchedEffect(focusId, model.ideas.size) {
        val i = model.ideas.indexOfFirst { it.id == focusId }
        if (i >= 0) list.animateScrollToItem(1 + (if (model.done.isNotEmpty()) 1 else 0) + (if (model.status.isNotEmpty()) 1 else 0) + i)
    }
    LazyColumn(Modifier.fillMaxWidth(), state = list, contentPadding = PaddingValues(start = 16.dp, end = 16.dp, bottom = 28.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(bottom = 4.dp)) {
                Text("For you", fontSize = 20.sp, fontWeight = FontWeight.SemiBold, color = Ui.Ink, modifier = Modifier.weight(1f))
                Text("Refresh", color = if (model.busy) Ui.Line2 else Ui.Accent, fontSize = 15.sp,
                    modifier = Modifier.clickable(enabled = !model.busy) { scope.launch { model.load(onUnpaired) } }.padding(6.dp))
            }
        }
        if (model.done.isNotEmpty()) item { DoneForYouBox(model.done) }
        if (model.status.isNotEmpty()) item { Text(model.status, style = Small.copy(fontSize = 14.sp), modifier = Modifier.padding(4.dp)) }
        items(model.ideas, key = { it.id }) { idea -> IdeaCard(idea, model, scope, onUnpaired) }
    }
}

/**
 * "Done for you" (task 55): one plain line per standing rule that ran today, same words as the
 * laptop. No buttons: an undo would be a new action and needs its own approval task.
 */
@Composable
fun DoneForYouBox(lines: List<DoneLine>) {
    CardBox(background = Ui.GoodBg, border = Ui.GoodBg) {
        Text("DONE FOR YOU", style = Label.copy(color = Ui.Good))
        for (d in lines) {
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                if (d.at.isNotEmpty()) Text(d.at, fontSize = 14.sp, color = Ui.Muted)
                Text(d.text, fontSize = 14.sp, color = if (d.ok) Ui.Ink else Ui.Muted)  // the laptop's line already says "Didn't work:"
            }
        }
    }
}

/**
 * The laptop's Allow card on the phone (task 51b), amber like the laptop window's. One change,
 * or several with tick boxes (task 48). If the laptop asks for the PIN, Allow sends it; a wrong
 * PIN keeps the card open. The PIN is only held in this card while it is shown and never saved.
 */
@Composable
fun AllowCardView(card: AllowCard, onAnswered: () -> Unit = {}) {
    val scope = rememberCoroutineScope()
    val ticked = remember(card.id) { mutableStateMapOf<Int, Boolean>().apply { card.items.indices.forEach { put(it, true) } } }
    var pin by remember(card.id) { mutableStateOf("") }
    var error by remember(card.id) { mutableStateOf("") }
    var answer by remember(card.id) { mutableStateOf("") }
    var sending by remember(card.id) { mutableStateOf(false) }

    fun decide(ok: Boolean) {
        val link = PhoneSession.link ?: return
        val token = PhoneSession.token ?: return
        val picks = card.items.indices.filter { ticked[it] == true }
        val needPin = ok && card.needsPin(picks)
        if (needPin && pin.isEmpty()) { error = "Enter your PIN to allow."; return }
        sending = true
        scope.launch {
            val end = withContext(Dispatchers.IO) {
                LaptopLink.ideas(link, token).approve(card, ok, picks, if (needPin) pin else null)
            }
            sending = false
            pin = ""
            when (end) {
                is ApproveEnd.WrongPin -> error = end.message
                is ApproveEnd.Sent -> {
                    answer = when {
                        !ok || picks.isEmpty() -> "Not allowed"
                        card.list -> "Allowed ${picks.size} of ${card.items.size}"
                        else -> "Allowed"
                    }
                    onAnswered()
                }
                else -> { answer = "Not allowed"; error = end.message; onAnswered() }
            }
        }
    }

    CardBox(background = Ui.WarnBg, border = Ui.WarnBg) {
        Text(card.question, fontWeight = FontWeight.SemiBold, fontSize = 15.sp, color = Ui.Ink)
        card.items.forEachIndexed { i, item ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (card.list) Checkbox(checked = ticked[i] == true, enabled = answer.isEmpty() && !sending,
                    onCheckedChange = { ticked[i] = it },
                    colors = CheckboxDefaults.colors(checkedColor = Ui.Accent))
                Text(item.text + if (item.pin && card.list) " (PIN)" else "", fontSize = 15.sp, color = Ui.Ink2)
            }
        }
        if (answer.isEmpty() && card.needsPin(card.items.indices.filter { ticked[it] == true })) {
            OutlinedTextField(value = pin, onValueChange = { pin = it }, label = { Text("Your PIN") },
                visualTransformation = PasswordVisualTransformation(), singleLine = true,
                shape = RoundedCornerShape(10.dp), modifier = Modifier.fillMaxWidth(),
                colors = OutlinedTextFieldDefaults.colors(focusedBorderColor = Ui.Accent, unfocusedContainerColor = Ui.Panel,
                    focusedContainerColor = Ui.Panel),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword))
        }
        if (error.isNotEmpty()) Text(error, style = Small)
        if (answer.isNotEmpty()) Text(answer, fontSize = 14.sp, fontWeight = FontWeight.Medium, color = Ui.Warn)
        else Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            PrimaryButton("Allow", onClick = { decide(true) }, enabled = !sending, modifier = Modifier.weight(1f))
            SecondaryButton("Don't allow", onClick = { decide(false) }, enabled = !sending, modifier = Modifier.weight(1f))
        }
    }
}
