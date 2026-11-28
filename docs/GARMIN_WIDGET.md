# Enclave Garmin watch widget — the watch day format

Task 25. Daily health numbers straight from the watch (The owner's Garmin watch) to Enclave,
without the Garmin cloud, a Garmin login or Gadgetbridge:

```
watch widget (25b, Monkey C)  →  Enclave Android app (25c)  →  POST /api/phone/health  →  Enclave's vault
     Communications.transmit        Connect IQ Mobile SDK         (the paired Wi-Fi link, task 52)
                                                                   or a data/inbox/garmin_watch_*.json file
```

This page fixes the **format** (25a) and how to build and put the widget on the watch (25b, at the end).

## The file

The phone saves each message from the watch as `garmin_watch_<YYYYMMDD_HHMMSS>.json` in
Enclave's `data/inbox/`. On the next unlock Enclave reads it into the encrypted vault and deletes
it (`keystone/garmin_watch.py`, called by `keystone/health.py`).

```json
{
  "source": "garmin-watch",
  "version": 1,
  "device": "fr165",
  "sent": "2026-11-25T08:12:00",
  "days": [
    {
      "date": "2026-11-24",
      "resting_hr": 54,
      "steps": 11234,
      "stress_avg": 29,
      "body_battery_low": 22,
      "body_battery_high": 81,
      "vigorous_min": 38,
      "moderate_min": 12,
      "workout_type": "running",
      "workout_min": 46,
      "workout_km": 8.2,
      "workout_hr": 151
    }
  ]
}
```

| Field | Required | Meaning |
|---|---|---|
| `source` | yes | Always `"garmin-watch"`. |
| `version` | yes | Format version, a whole number. This page is version **1**. |
| `device` | no | Watch model, e.g. `"fr165"`. Not stored. |
| `sent` | no | Local time the watch sent it. Not stored. |
| `days` | yes | 1 to 14 day objects (the watch keeps a few days queued while the phone is away). |

Each day (all fields optional except `date`; leave out what the watch can't read — never send 0
for "unknown"):

| Field | Unit | Allowed | Watch API (25b) |
|---|---|---|---|
| `date` | `YYYY-MM-DD`, local | a real date | `Time.Gregorian` |
| `resting_hr` | bpm | 0–250 | `UserProfile.getProfile().restingHeartRate` / `ActivityMonitor` |
| `steps` | steps | 0–200 000 | `ActivityMonitor.getInfo().steps` / `getHistory()` |
| `stress_avg` | 0–100 | 0–100 | average of `SensorHistory.getStressHistory()` for the day |
| `body_battery_low` | 0–100 | 0–100 | min of `SensorHistory.getBodyBatteryHistory()` for the day |
| `body_battery_high` | 0–100 | 0–100 | max of the same |
| `vigorous_min` | minutes | 0–1440 | `ActivityMonitor.getInfo().activeMinutesDay.vigorous` |
| `moderate_min` | minutes | 0–1440 | `...activeMinutesDay.moderate` |
| `workout_type` | text ≤ 40 chars | e.g. `running` | last activity's sport |
| `workout_min` | minutes | 0–1440 | last activity's duration |
| `workout_km` | km | 0–1000 | last activity's distance |
| `workout_hr` | bpm | 0–250 | last activity's average heart rate (not sent by the 25b widget: `UserActivity` has no heart rate) |

The names are the same as the other health sources in `keystone/health.py`, so a watch day
merges with the phone app, Life Dashboard and Garmin export days for the same date. The day's
`sources` list then also says `Garmin watch (Enclave widget)`.

Not in the format: sleep and HRV status. As far as we know Connect IQ apps can't read sleep
score or HRV status on the FR165; sleep keeps coming from Health Connect (phone app or Life
Dashboard). 25b checks this on the real watch and notes it in `docs/RESEARCH.md`.

## What Enclave does with a file

- A value that is not a number, is negative or is above the "Allowed" range is dropped (never
  guessed); the rest of the day still imports.
- A day without a valid `date` is skipped; the other days still import.
- The same date twice in one file: the later entry wins. A newer file for a date updates it.
- `version` higher than Enclave knows → the file is **not** imported and stays in
  `data/inbox/`; the terminal version (`--cli`) says at unlock, e.g. *"garmin_watch_….json: the watch sent format
  version 2, but this Enclave only reads up to version 1; update Enclave, then it will import."*
- No `version`, no `days`, or not a single dated day → skipped and left in the inbox.

## Changing the format

Adding an optional field that older Enclaves can ignore: keep `version` 1. Changing the meaning
or unit of a field: raise `version`, update `garmin_watch.VERSION` and this page in the same PR.

## Try it on the laptop

1. Copy `tests/data/garmin_watch/garmin_watch_20261125_081200.json` into the `data\inbox\`
   folder (in the `enclave` folder when running from source, or on the key). Create the folder
   if it isn't there.
2. Start Enclave from source with `python -m keystone --cli` and unlock. It prints
   `Health: imported 2 day(s).`
3. Ask "how many steps did I do on 24 November, and where does that number come from?" — the
   answer says 11,234 steps from "Garmin watch (Enclave widget)".
4. To see the "newer version" message, copy `garmin_watch_20261125_100000_v2.json` too: the
   start says why it was skipped, and the file stays in the inbox.

## The widget (25b)

The source is in `watch/` (Monkey C):

| File | What it does |
|---|---|
| `manifest.xml` | App id, FR165 (and FR165 Music), permissions: Background, Communications, SensorHistory, UserProfile. No Positioning, no web. |
| `source/EnclaveApp.mc` | Starts the hourly background service; when it reports back, saves the "synced" time. |
| `source/Collect.mc` | Reads today's numbers (table above) with a `has` check for every API. |
| `source/Sync.mc` | Keeps up to 7 days queued on the watch (one per date) and sends them with `Communications.transmit` to the phone app. Emptied once the phone confirms. |
| `source/Views.mc` | The glance / widget line: "Enclave: synced 08:12" or "Enclave: not synced yet". |

The phone side is task 25c, see "The phone app (25c)" below.

### Build it (once, on the Windows laptop)

1. Install the **Connect IQ SDK Manager** from https://developer.garmin.com/connect-iq/sdk/ ,
   sign in with your Garmin account, download the newest SDK and the device for your watch model.
2. Install **Visual Studio Code** and the extension **Monkey C** (by Garmin).
3. In VS Code: `Ctrl+Shift+P` → **Monkey C: Generate a Developer Key** → save it somewhere
   outside the repo (e.g. `C:\Users\<you>\garmin\developer_key`). Never commit it.
4. **File → Open Folder** → the `watch` folder of the repo.
5. `Ctrl+Shift+P` → **Monkey C: Build for Device** → **fr165** → it writes `bin\watch.prg`
   (`watch/bin/` is in `.gitignore`).
6. Optional: **Run → Run Without Debugging** opens the simulator; **File → Edit Persistent
   Storage** and **Simulation → Background Events → Trigger** let you fire the hourly run.

### Put it on the watch (sideload)

1. Plug the FR165 into the laptop with its USB cable. It shows up as a drive named `GARMIN`.
2. Copy `watch\bin\watch.prg` into `GARMIN\APPS\` on the watch. Rename it to `Enclave.prg`.
3. Unplug. On the watch, scroll the glances: "Enclave: not synced yet" appears. If it isn't
   there: hold UP (menu) → Glances → Add → Enclave.
4. To remove it later: delete `GARMIN\APPS\Enclave.prg` with the watch plugged in.

### What to check on the real watch

- The glance shows up and the watch doesn't say "IQ!" (crash). If it does, the crash log is in
  `GARMIN\APPS\LOGS\CIQ_LOG.YML` — paste it into a question for the Builder.
- In the simulator (step 6), after triggering a background event, **File → View Application
  Storage** shows the `queue` with today's numbers. Note which fields are missing on the FR165
  (we expect no `workout_hr`, and no sleep or HRV at all).

## The phone app (25c)

The Enclave phone app listens for the widget through the **Garmin Connect** app on the phone
(Garmin's Connect IQ Mobile SDK, `com.garmin.connectiq:ciq-companion-app-sdk`, over Bluetooth; no
Garmin login inside Enclave, no internet). Code: `android/.../WatchMessage.kt` (checks the message,
same rules as `keystone/garmin_watch.py`, unit-tested on the sample files above) and `WatchLink.kt`
(the SDK part).

- A message is checked, then its days wait **in memory only** (never saved on the phone).
- While the phone is paired with the laptop, the days go to `POST /api/phone/health` in the watch
  format; the laptop stores them in the vault with the source "Garmin watch (Enclave widget)".
  If the laptop is away or locked, the app tries again every minute while it is open.
- Settings → under "Health & screen time" shows one line: e.g. *"Garmin watch: 2 days received
  at 08:12."* then *"Garmin watch: sent to the laptop at 08:12."*
- A newer format version from the watch is not sent on; the line says to update the phone app.
- Limit for now: the phone app must be **open** (and paired) when the widget sends, because the
  watch empties its queue once Garmin Connect has the message.

### Try it with the real watch (The owner)

1. Install the newest phone app (GitHub → Releases → `phone-latest` → `Enclave.apk`, or the
   `enclave-debug-apk` download of this PR's "android" check). Garmin Connect must be installed
   and the FR165 paired in it.
2. Put the widget on the watch (see "Put it on the watch" above).
3. On the laptop: `python -m keystone` → unlock → Settings → Pair phone. On the phone: scan the QR.
4. Keep the Enclave phone app open. On the watch: open the Enclave glance (a send runs at least
   hourly; opening the widget doesn't force one). In the simulator you can trigger it instead.
5. Phone Settings shows "Garmin watch: … received", then "sent to the laptop". On the laptop ask
   "what was my Body Battery today, and where does it come from?" — it says "Garmin watch (Enclave widget)".
