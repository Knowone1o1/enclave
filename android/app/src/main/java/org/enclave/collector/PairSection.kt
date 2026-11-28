package org.enclave.collector

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * "Scan to pair": scan the laptop's QR, send the code, keep the token in memory only (task 49b).
 * Shared by the start screen and Settings so both show the same status.
 */
class Pairer {
    var paired by mutableStateOf(PhoneSession.paired)
    var busy by mutableStateOf(false)
    var status by mutableStateOf("")

    fun scan(context: Context, scope: CoroutineScope) {
        val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
        GmsBarcodeScanning.getClient(context, options).startScan()
            .addOnSuccessListener { pairWith(it.rawValue, scope) }
            .addOnFailureListener { status = "Could not scan: ${it.javaClass.simpleName}" }
    }

    fun pairWith(text: String?, scope: CoroutineScope) {
        val link = PairLink.parse(text)
        if (link == null) { status = "That is not an Enclave pairing QR."; return }
        busy = true
        status = "Pairing with ${link.host}…"
        scope.launch {
            val result = withContext(Dispatchers.IO) { LaptopLink.pair(link) }
            if (result is PairResult.Paired) PhoneSession.start(link, result.token)
            paired = PhoneSession.paired
            status = result.message
            busy = false
        }
    }

    fun unpair(message: String = "Unpaired.") {
        PhoneSession.end(); paired = false; status = message
    }
}

/** Shown instead of the chat until the phone is paired with the laptop. */
@Composable
fun PairPrompt(pairer: Pairer, onScan: () -> Unit, onSettings: () -> Unit, modifier: Modifier = Modifier) {
    Column(modifier.fillMaxSize().padding(horizontal = 28.dp), horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(12.dp, Alignment.CenterVertically)) {
        AppTile(56.dp)
        Text("Pair with your laptop", fontSize = 24.sp, fontWeight = FontWeight.SemiBold, color = Ui.Ink)
        Text("Enclave runs on your laptop. Pair once and chat with it from here — over your own Wi-Fi, " +
            "nothing in the cloud.", style = Small.copy(fontSize = 15.sp, lineHeight = 21.sp), textAlign = TextAlign.Center)
        Text("On the laptop: Settings → Pair phone", fontSize = 14.sp, color = Ui.Ink2, fontWeight = FontWeight.Medium,
            modifier = Modifier.padding(top = 4.dp))
        PrimaryButton(if (pairer.busy) "Pairing…" else "Scan to pair", onClick = onScan, enabled = !pairer.busy,
            modifier = Modifier.fillMaxWidth().padding(top = 8.dp))
        SecondaryButton("Other options", onClick = onSettings, modifier = Modifier.fillMaxWidth())
        if (pairer.status.isNotEmpty()) Text(pairer.status, style = Small, textAlign = TextAlign.Center)
    }
}
