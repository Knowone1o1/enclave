# Enclave phone app

**Screens (0.3):** styled like the laptop window (light greys, blue `#0066CC`). Before pairing the app
shows *Pair with your laptop* + **Scan to pair**. After pairing, the main screen is the **chat** with your
laptop; the start screen shows the top **For you** ideas, the bulb button opens all of them (+ Done for you).
The gear opens **Settings**: pairing (scan, paste a link, unpair), Health Connect, screen time, Send
today's health, Export to a file, the last 7 days, clear the chat and the app version.

A small Android app that reads your phone's own data and saves it as one file for the key.
Its only network use is talking to **your own laptop** on your Wi-Fi after you pair it
(task 49b). There is no account and no cloud; nothing leaves the phone unless you export the
file or send it to the paired laptop.

What it reads (last 7 days, read-only):
- Health Connect: sleep, steps, resting heart rate, workouts (asks for each one).
- Screen time per app (Settings → Usage access → Enclave → on).

**Export** saves `enclave-<date>.json` in a folder you pick. Pick a folder on the phone (e.g.
Downloads) and move the file with a USB cable; avoid cloud folders for private data. Copy it into
the key's `data\inbox` folder; Enclave imports it at unlock and deletes the file
(see `parse_enclave_json` in `keystone/health.py`).

## Pair with the laptop (task 49b)
1. Laptop: unlock Enclave → Settings → **Pair phone** (shows a QR, valid 2 minutes, one use).
2. Phone: **Scan to pair** (Google's scanner from Play services; no camera permission for this
   app) — or paste the pairing link.
3. The phone checks the laptop's certificate against the fingerprint in the QR (refuses any
   other device), sends the code to `POST https://<laptop>:<port>/api/phone/pair`
   `{"code": "123456"}` and gets back `{"token": "..."}`.
4. The token stays in memory only. Close the app or lock Enclave → pair again.

## Chat with the laptop (task 51a)
After pairing, a **Chat** box appears under the pairing section. The message goes to
`POST https://<laptop>:<port>/api/phone/chat` (same pinned certificate, `Authorization: Bearer
<token>`); the answer streams in word by word and ends with the same small line as the window,
e.g. `Chat · 2.1 s · 38 words/s · on this laptop`. The conversation is kept in memory only.
If an answer needs your OK, the laptop's Allow card shows up under the answer (see below).
Code: `PhoneChat.kt` (tested against a fake server in `PhoneChatTest.kt`) and `ChatSection.kt`.

## For you ideas and Allow cards (task 51b)
Above the chat, **For you** lists the laptop's ideas (`GET /api/phone/ideas`), with **Do it**
for ideas that have a ready action (`POST /api/phone/do {"id"}`). When an action asks first, the
laptop's **Allow card** appears on the phone: one change, or several with tick boxes (untick
what you don't want). Allow / Don't allow goes to `POST /api/phone/approve`. If the laptop asks
for your PIN (e.g. for a delete), type it on the card; a wrong PIN keeps the card open and says
how many tries are left. The phone only shows the laptop's card and sends your answer: the
laptop's approval gate decides what runs. Nothing (PIN included) is saved on the phone.
Code: `PhoneIdeas.kt` (tested in `PhoneIdeasTest.kt`) and `IdeasSection.kt` (the screen).

## A buzz for a new idea (task 66)
While paired, the app checks the laptop's ideas every 60 s (open or in the background; no
service keeps running after the app closes). A new idea id while the app is in the background
-> one notification with the idea's line; tapping it opens the app on that card (the OK still
happens in the card). On the lock screen it only says "A new idea from your laptop". Android 13+
asks once whether notifications are OK; "Not now" or Don't allow -> no buzz, everything else
works. Lock or unpair -> the checks stop and the notifications are removed. The seen ids are in
memory only. Code: `IdeaAlerts.kt` (tested in `IdeaAlertsTest.kt`) and `IdeaNotice.kt`.

## Install without Android Studio
1. On GitHub: the PR or commit → **Checks** → **android** → Summary → *Artifacts* →
   `enclave-debug-apk` (a zip). Unzip it: `app-debug.apk`.
2. Copy the APK to the phone, open it, allow "install unknown apps" for your file app.

## Build it yourself
Android Studio → Open → this `android` folder → Run. Or with Gradle 8.14 and the Android SDK:
`gradle -p android testDebugUnitTest assembleDebug`.

Test data without a real watch: Android Studio emulator + Google's *Health Connect Toolbox*
app to insert sleep/steps.
