package org.enclave.collector

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.Typography
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/** The laptop window's colours (keystone/ui/index.html :root), so phone and laptop look alike. */
object Ui {
    val Accent = Color(0xFF0066CC)
    val Tint = Color(0xFFEAF2FC)
    val Ink = Color(0xFF1D1D1F)
    val Ink2 = Color(0xFF3A3A3C)
    val Muted = Color(0xFF6E6E73)
    val Line = Color(0xFFE3E3E8)
    val Line2 = Color(0xFFC7C7CC)
    val Bg = Color(0xFFF5F5F7)
    val Panel = Color.White
    val Seg = Color(0xFFEBEBEF)
    val Good = Color(0xFF1E6B3A)
    val GoodBg = Color(0xFFE7F5EC)
    val Warn = Color(0xFF8A5A00)
    val WarnBg = Color(0xFFFFF6E0)
}

@Composable
fun EnclaveTheme(content: @Composable () -> Unit) {
    val base = Typography()
    MaterialTheme(
        colorScheme = lightColorScheme(
            primary = Ui.Accent, onPrimary = Color.White, background = Ui.Bg, onBackground = Ui.Ink,
            surface = Ui.Panel, onSurface = Ui.Ink, surfaceVariant = Ui.Seg, onSurfaceVariant = Ui.Muted,
            outline = Ui.Line2, outlineVariant = Ui.Line, secondaryContainer = Ui.Tint,
        ),
        typography = base.copy(
            bodyLarge = base.bodyLarge.copy(fontSize = 16.sp, lineHeight = 23.sp, color = Ui.Ink),
            bodyMedium = base.bodyMedium.copy(fontSize = 15.sp, lineHeight = 21.sp, color = Ui.Ink),
            bodySmall = base.bodySmall.copy(fontSize = 13.sp, lineHeight = 18.sp, color = Ui.Muted),
        ),
        content = content,
    )
}

val Small = TextStyle(fontSize = 13.sp, lineHeight = 18.sp, color = Ui.Muted)
val Label = TextStyle(fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = Ui.Muted, letterSpacing = 0.4.sp)

/** Blue, filled: the main action on a screen or card. */
@Composable
fun PrimaryButton(text: String, onClick: () -> Unit, modifier: Modifier = Modifier, enabled: Boolean = true) {
    Button(onClick = onClick, enabled = enabled, modifier = modifier.heightIn(min = 44.dp),
        shape = RoundedCornerShape(10.dp), contentPadding = PaddingValues(horizontal = 18.dp),
        colors = ButtonDefaults.buttonColors(containerColor = Ui.Accent, contentColor = Color.White,
            disabledContainerColor = Ui.Seg, disabledContentColor = Ui.Line2)) {
        Text(text, fontWeight = FontWeight.SemiBold, fontSize = 15.sp)
    }
}

/** Light grey: the second choice ("Don't allow", "Dismiss", "Unpair"). */
@Composable
fun SecondaryButton(text: String, onClick: () -> Unit, modifier: Modifier = Modifier, enabled: Boolean = true) {
    Button(onClick = onClick, enabled = enabled, modifier = modifier.heightIn(min = 44.dp),
        shape = RoundedCornerShape(10.dp), contentPadding = PaddingValues(horizontal = 18.dp),
        colors = ButtonDefaults.buttonColors(containerColor = Ui.Seg, contentColor = Ui.Ink,
            disabledContainerColor = Ui.Seg, disabledContentColor = Ui.Line2)) {
        Text(text, fontWeight = FontWeight.Medium, fontSize = 15.sp)
    }
}

/** White rounded card with a hairline border, like the laptop's panels. */
@Composable
fun CardBox(modifier: Modifier = Modifier, background: Color = Ui.Panel, border: Color = Ui.Line,
            content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(background)
            .border(1.dp, border, RoundedCornerShape(14.dp)).padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp), content = content,
    )
}

/** Small uppercase heading above a group ("LAPTOP", "HEALTH & SCREEN TIME"). */
@Composable
fun SectionLabel(text: String, modifier: Modifier = Modifier) {
    Text(text.uppercase(), style = Label, modifier = modifier.padding(start = 4.dp, top = 8.dp))
}

/** Round 40 dp icon button for the top bar, with an optional count badge. */
@Composable
fun IconCircle(onClick: () -> Unit, description: String, badge: Int = 0, active: Boolean = false,
               icon: DrawScope.(Color) -> Unit) {
    Box(Modifier.size(44.dp), contentAlignment = Alignment.Center) {
        Box(
            Modifier.size(40.dp).clip(CircleShape).background(if (active) Ui.Tint else Color.Transparent)
                .clickable(onClickLabel = description, onClick = onClick),
            contentAlignment = Alignment.Center,
        ) {
            Canvas(Modifier.size(22.dp)) { icon(if (active) Ui.Accent else Ui.Ink2) }
        }
        if (badge > 0) {
            Box(Modifier.align(Alignment.TopEnd).offset(x = (-2).dp, y = 2.dp).size(17.dp).clip(CircleShape)
                .background(Ui.Accent), contentAlignment = Alignment.Center) {
                Text(if (badge > 9) "9+" else badge.toString(), color = Color.White, fontSize = 10.sp,
                    fontWeight = FontWeight.Bold)
            }
        }
    }
}

/** The blue rounded app tile with a sparkle, same as the laptop window's logo. */
@Composable
fun AppTile(size: Dp = 32.dp) {
    Box(
        Modifier.size(size).clip(RoundedCornerShape(size * 0.28f))
            .background(Brush.linearGradient(listOf(Color(0xFF3B8EEA), Ui.Accent))),
        contentAlignment = Alignment.Center,
    ) {
        Canvas(Modifier.size(size * 0.6f)) { sparkle(Color.White) }
    }
}

/** Status dot + words: "On your laptop" (green) or "Not paired" (grey). */
@Composable
fun StatusPill(paired: Boolean, host: String?) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        Box(Modifier.size(7.dp).clip(CircleShape).background(if (paired) Color(0xFF34C759) else Ui.Line2))
        Text(if (paired) "Connected to your laptop" + (host?.let { " · $it" } ?: "") else "Not paired",
            style = Small, maxLines = 1)
    }
}

/** A tappable settings row: title, optional detail line, optional value on the right. */
@Composable
fun SettingRow(title: String, detail: String = "", value: String = "", enabled: Boolean = true,
               titleColor: Color = Ui.Ink, onClick: (() -> Unit)? = null) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp)
            .let { if (onClick != null && enabled) it.clickable(onClick = onClick) else it }
            .padding(horizontal = 14.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, color = if (enabled) titleColor else Ui.Line2, fontSize = 16.sp)
            if (detail.isNotEmpty()) Text(detail, style = Small)
        }
        if (value.isNotEmpty()) Text(value, style = Small)
        if (onClick != null && enabled) Canvas(Modifier.padding(start = 8.dp).size(14.dp)) { chevronRight(Ui.Line2) }
    }
}

/** A white group of settings rows with hairlines between them (iOS-style). */
@Composable
fun SettingsGroup(content: @Composable ColumnScope.() -> Unit) {
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(Ui.Panel)
            .border(1.dp, Ui.Line, RoundedCornerShape(14.dp)),
        content = content,
    )
}

@Composable
fun Hairline() {
    Box(Modifier.fillMaxWidth().padding(start = 14.dp).height(1.dp).background(Ui.Line))
}

// ---------------------------------------------------------------- icons (drawn, no icon library)

private fun DrawScope.stroke(w: Float = 1.8f) = Stroke(width = w * density, cap = StrokeCap.Round)

fun DrawScope.sparkle(c: Color) {
    val w = size.width; val h = size.height
    val p = Path().apply {
        moveTo(w * 0.5f, 0f)
        quadraticTo(w * 0.56f, h * 0.44f, w, h * 0.5f)
        quadraticTo(w * 0.56f, h * 0.56f, w * 0.5f, h)
        quadraticTo(w * 0.44f, h * 0.56f, 0f, h * 0.5f)
        quadraticTo(w * 0.44f, h * 0.44f, w * 0.5f, 0f)
        close()
    }
    drawPath(p, c)
}

fun DrawScope.gearIcon(c: Color) {
    val r = size.minDimension / 2f
    val center = Offset(size.width / 2f, size.height / 2f)
    for (i in 0 until 8) {
        rotate(i * 45f, center) {
            drawLine(c, Offset(center.x, center.y - r * 0.62f), Offset(center.x, center.y - r * 0.95f),
                strokeWidth = 3.2f * density, cap = StrokeCap.Round)
        }
    }
    drawCircle(c, r * 0.62f, center, style = stroke())
    drawCircle(c, r * 0.24f, center, style = stroke())
}

fun DrawScope.bulbIcon(c: Color) {
    val w = size.width; val h = size.height
    drawCircle(c, w * 0.30f, Offset(w * 0.5f, h * 0.38f), style = stroke())
    drawLine(c, Offset(w * 0.38f, h * 0.78f), Offset(w * 0.62f, h * 0.78f), strokeWidth = 1.8f * density, cap = StrokeCap.Round)
    drawLine(c, Offset(w * 0.42f, h * 0.92f), Offset(w * 0.58f, h * 0.92f), strokeWidth = 1.8f * density, cap = StrokeCap.Round)
    drawLine(c, Offset(w * 0.42f, h * 0.64f), Offset(w * 0.42f, h * 0.78f), strokeWidth = 1.8f * density, cap = StrokeCap.Round)
    drawLine(c, Offset(w * 0.58f, h * 0.64f), Offset(w * 0.58f, h * 0.78f), strokeWidth = 1.8f * density, cap = StrokeCap.Round)
}

fun DrawScope.arrowUp(c: Color) {
    val w = size.width; val h = size.height
    drawLine(c, Offset(w / 2, h * 0.85f), Offset(w / 2, h * 0.15f), strokeWidth = 2.2f * density, cap = StrokeCap.Round)
    drawLine(c, Offset(w / 2, h * 0.15f), Offset(w * 0.2f, h * 0.45f), strokeWidth = 2.2f * density, cap = StrokeCap.Round)
    drawLine(c, Offset(w / 2, h * 0.15f), Offset(w * 0.8f, h * 0.45f), strokeWidth = 2.2f * density, cap = StrokeCap.Round)
}

fun DrawScope.chevronLeft(c: Color) {
    val w = size.width; val h = size.height
    drawLine(c, Offset(w * 0.65f, h * 0.15f), Offset(w * 0.3f, h * 0.5f), strokeWidth = 2.2f * density, cap = StrokeCap.Round)
    drawLine(c, Offset(w * 0.3f, h * 0.5f), Offset(w * 0.65f, h * 0.85f), strokeWidth = 2.2f * density, cap = StrokeCap.Round)
}

fun DrawScope.chevronRight(c: Color) {
    val w = size.width; val h = size.height
    drawLine(c, Offset(w * 0.35f, h * 0.15f), Offset(w * 0.7f, h * 0.5f), strokeWidth = 2f * density, cap = StrokeCap.Round)
    drawLine(c, Offset(w * 0.7f, h * 0.5f), Offset(w * 0.35f, h * 0.85f), strokeWidth = 2f * density, cap = StrokeCap.Round)
}

fun DrawScope.plusIcon(c: Color) {
    val w = size.width; val h = size.height
    drawLine(c, Offset(w / 2, h * 0.2f), Offset(w / 2, h * 0.8f), strokeWidth = 1.9f * density, cap = StrokeCap.Round)
    drawLine(c, Offset(w * 0.2f, h / 2), Offset(w * 0.8f, h / 2), strokeWidth = 1.9f * density, cap = StrokeCap.Round)
}
