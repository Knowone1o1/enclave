# Research notes

Newest first. Researcher agent adds dated entries; keep each under ~10 lines with links.

## 2026-11-27 — Scan: Terra sues Garmin over data sync, Kenya wants tamper-evident agent logs, a 27B on CPU is ~3 tok/s (Researcher)
- **Terra sues Garmin** (filed 24 Nov, California): Garmin cut off the wearable-data middleman Terra; Terra says
  hundreds of thousands of users' apps lost Garmin sync (its own unverified figure), and Intervals Pro shut down in
  October amid the same uncertainty. Only Terra's side is public. → Third-party Garmin bridges are fragile; our path
  (The owner's own account export, later his own Personal API key) doesn't depend on any of them.
  https://gadgetsandwearables.com/2026/11/27/terra-garmin-lawsuit-watch-data-sync
- **Kenya's data regulator** (AI guidance note, Nov 2026 version): agents need documented human approval before
  payments, handing personal data to others or other irreversible acts, controls to pause/stop/roll back, and a
  **complete, tamper-evident log** of actions, tools used, data touched and approvals. → Our gate, Stop (task 71),
  Move back (68) and Agent log (70) match; the one gap is "tamper-evident".
  https://ppc.land/kenyas-privacy-regulator-says-ai-agents-need-human-approval-before-paying
- OpenAI's new Health Privacy Notice (in force 19 Nov) **reverses the July promise**: chats that use linked health data
  can now train models unless "Improve the model" is switched off (on by default for Free/Plus/Pro); raw Health
  Connect data itself is still kept out. → Sharper version of the 26 Nov pitch line: their promise changed after four
  months; ours is enforced by design, not by a policy page.
  https://kantan.news/news/openai-changes-course-chatgpt-health-chats-now-used-for-model-training
- **Ternary Bonsai 2.5 27B** tested on a CPU-only box (8 cores, 15 GiB, 24 Nov): tool calls worked, but **3.3 tok/s**
  generation and 7.6 tok/s prompt reading, ~48 s per tool call; the 7.67 GB `Q2_0` file needs llama.cpp ≥ b11556
  (older builds load it and output garbage), the 5.9 GB file needs PrismML's fork. → Confirms big models on CPU are
  batch-only; for the Base they need the GPU. https://readmodelmag.com/stories/bonsai-2-5-27b-tested
- **Raon-1 nano** (KRAFTON, 25 Nov, Apache 2.0): 3.2B dense model (1.6B of it a per-layer embedding table) with tool
  calling, Korean + English, GGUF for llama.cpp on CPU; no Ollama tag or CPU speeds given. → A possible bench
  candidate next to qwen3:4b, but English-only users gain little; low priority.
  https://huggingface.co/KRAFTON/Raon-1-nano-litert-lm
- **Sentient OS** (YC launch, 26 Nov): open-source on-device assistant for 8 GB Apple-silicon Macs; keeps what it
  learns about you in an editable **Markdown folder**, but its agent can use your ChatGPT/Claude subscription and
  those cloud features get task context. → Another "knows your life" rival; our edge stays encryption (their notes
  are plaintext files) and no cloud by default. https://ycombinator.com/launches/WUE-sentient-os-on-device-ai-that-knows-you-and-takes-over-your-work
- Ollama 0.40.19 (27 Nov) is again Inkling 2 / Apple-MLX work, nothing for the Snapdragon CPU; Ghost Core: no new
  price, review or criticism, only job ads for inference engineers (still $3,499).
  https://precisdaily.com/article/ollama-release-v0-40-19-includes-model-and-component-updates ,
  https://outgeek.org/journal/15-teams-hiring-techies-now-including-a-seed-startup-paying-

Suggested tasks (Planner decides):
- Make the Agent log tamper-evident: each vault entry stores a hash of the previous entry (a simple chain), and the
  log view shows "log checked" or "log was changed" when the chain breaks. Plain Python (`hashlib`), stays in the
  vault, no new dependency. Touches the vault → `needs-owner`.

## 2026-11-26 — Scan: LFM3 1 GB model (not on Windows Ollama yet), 27B on an 8 GB CPU, health-chatbot laws (Researcher)
- Liquid AI **LFM3-1.7B** (18 Nov): ~1 GB at 4-bit, tool calling, 256K context; Liquid claims a higher benchmark
  average than Qwen3.5-9B. It is a **hybrid** (13 convolution + 5 sliding-window + 6 global-attention layers), and
  Ollama runs it **only on Apple hardware** so far (v0.40.12, "Linux/Windows coming soon"); llama.cpp needs ≥ b11960.
  → Can't try it on the Snapdragon through Ollama yet; when it lands, test warm-cache turns first (same prefix-cache
  risk as qwen3.5). https://docs.liquid.ai/lfm/models/lfm3-1.7b , https://github.com/ollama/ollama/releases
- **openset-llm** (MIT, new): runs PrismML's ternary Bonsai-2-27B (5.95 GB) on a plain CPU with 8 GB RAM, 17–20 tok/s
  on an AVX-512 Xeon (authors' numbers); normal AVX2 laptops are ~5x slower, ARM64 "builds, untested", Windows only
  via WSL2. → Not for the key or the Snapdragon; a possible **Base** engine if the gaming PC's CPU has AVX-512
  (Ryzen 7000/9000). New runtime → would be `needs-owner`.
  https://explainx.ai/blog/openset-llm-27b-model-cpu-only-8gb-ram-17-20-tokens-per-second-avx512-github-2026 ,
  https://github.com/opensetlabs/openset-llm
- ChatGPT Health on Android, the fine print: synced Health Connect data isn't used for training and is deleted
  within 30 days of disconnecting, but **chats about it can train models** unless "Improve the model" is off, and
  Health chats can create memories. → Clear pitch contrast: Enclave has no such toggle because nothing leaves the key.
  https://techprolonged.com/2026/11/chatgpt-on-android-can-now-read-health-connect-data
- California **AB 1979** (signed 30 Sep, in force 1 Jan 2027): businesses offering consumer health chatbots count as
  health care providers under the state's medical-confidentiality law (CMIA). → If Enclave is ever sold with health
  features, local-only storage helps but doesn't exempt us; worth a line in any future launch checklist.
  https://legal500.com/intelligence/united-states/food-drugs-healthcare-life-sciences/california-enacts-new-safeguards-for-clinical-ai-and-health-care-chatbot-privacy
- South Korea's revised health-data guidelines (26 Nov): LLMs used in care must run on domestic servers and must not
  store or train on the medical data typed in; ordinary subscription chatbots are off-limits for it. → Regulators keep
  landing on "health data in, nothing kept or trained", which is our design by default.
  https://en.sedaily.com/business/2026/11/26/korea-eases-rules-on-pseudonymized-medical-data-research
- **LocalAI 5.0** (18 Nov): desktop app (macOS/Linux), code sandbox with **no network by default**, and a file History
  tab with **Undo** for changes made by you or the model. → "Undo" is a good partner to our approval gate for
  agent file writes. https://localai.io/blog/localai-5-0/
- **llama.cpp v1.0.0** (13 Nov): llama-server got stricter defaults: CORS same-origin only, network tools refuse
  to start on a non-loopback address without an API key, media URLs pointing at LAN/private addresses refused.
  → Same idea as our Host check + token; if the Base ever serves the home LAN, copy these defaults.
  https://geekbyte.com/post/llama-cpp-v1-0-0-stable-api-release/
- Olares One (24 GB GPU personal AI box) is $300 off for Black Friday and adds the Strata engine for big models (25 Nov).
  No new Ghost Core news, prices or reviews since 22 Nov. → Price pressure on the boxes; the Base on an old PC stays
  the cheap path. https://globenewswire.com/news-release/2026/11/25/3410022/0/en/olares-announces-strata-sponsorship-and-300-black-friday-savings-on-olares-one.html

Suggested tasks (Planner decides):
- Agent "Undo" for file writes: before an approved write, keep the old version in the vault; one tap restores it.
- Question for the owner: which CPU is in the gaming PC (AVX-512 or not)? Decides whether openset-llm is worth a Base test.
- Add LFM3-1.7B to `--compare` once an Ollama release says it runs on Windows (warm-cache turns included).

## 2026-11-25 — Scan: qwen3.5 is a "hybrid" model (prompt-cache catch), 1 GB Bonsai 4B, privacy regulators on agents (Researcher)
- Ollama issue #19767 (18 Nov, no maintainer reply yet): on **hybrid** models (Qwen3.5/3.8 family, arch `qwen35`) Ollama
  often can't reuse the cached prompt; with one slot two agent sessions re-read every prompt from token 0 (~46 s vs ~1 s with
  `OLLAMA_NUM_PARALLEL=2`), and with many slots some still lose the cached system prompt. Qwen3.5-4B's own config shows the
  same hybrid layout (3 linear-attention layers, then 1 full-attention). → Our planned swap to `qwen3.5:4b` may lose the
  prefix caching we rely on; qwen3:4b-instruct-2507 is not hybrid. https://github.com/ollama/ollama/issues/19767 ,
  https://huggingface.co/Qwen/Qwen3.5-4B/blob/main/config.json
- PrismML **Bonsai 2** (docs dated 24 Nov, Apache 2.0): ternary-weight models in 2B / 4B / 9B / 27B with tool calling and
  thinking; the **4B is ~1 GB** (0.95–1.15 GB) and every size has a `Q2_0` GGUF for stock llama.cpp (the smallest formats
  need their fork). No CPU speed numbers for the small ones; Ollama support not stated. → Far less RAM and memory traffic
  than our 2.5 GB q4 model, which is what limits CPU speed; worth one bench run if Ollama loads it. https://docs.prismml.com
- Global Privacy Assembly (130+ regulators) adopted a **resolution on privacy-protective agentic AI** (17 Nov): restricted
  permissions, records of what agents did, human approval at significant steps, a way to **pause or stop** an agent; risks
  named include too much retention in agent memory. A comment piece adds that such logs hold personal data themselves and
  need minimising. → Matches our approval gate and "What went out"; any agent action history must live in the vault only.
  https://dig.watch/updates/global-privacy-assembly-adopts-five-resolutions ,
  https://securitybrief.co.uk/story/regulators-have-turned-gdpr-accountability-into-a-test-for-ai-agents
- Belgian regulator (APD decision 320/2026, 17 Nov): a chatbot app may not train its model on users' **sensitive** chat
  data (health etc.) without explicit consent asked beforehand; four months to fix, then daily penalties.
  → Clean pitch line for Enclave: nothing is sent or trained on, so the question never arises; keep health data out of
  the optional cloud boost. https://sonomos.ai/newsroom/belgium-apd-orders-chatbot-app-sensitive-data-ai-training-explicit-consent
- Garmin firmware 14.00 for the original **Bounce** kids' watch removed copying FIT files over USB ("privacy and
  cybersecurity"); Garmin won't bring it back. Nothing says the Forerunner line is affected. → A sign the USB route
  (`GARMIN/Monitor`, `GARMIN/Sleep`) can vanish with an update; keep the account export as the main path.
  https://the5krunner.com/2026/11/25/garmin-bounce-fit-file-access/
- No new Ghost Core news, prices or reviews since 22 Nov; no Ollama release since 0.40.18 (already noted 24 Nov).

Suggested tasks (Planner decides):
- Task 18 `--compare`: also time the **2nd and 3rd turn** and a chat → agent → chat switch (warm cache), not only the
  first reply, so a hybrid model's cache misses show up before we switch to `qwen3.5:4b`.
- Add Bonsai 2 4B (`Q2_0` GGUF) to the compare if `ollama create` accepts it; otherwise skip and note why.
  *Builder, 2026-11-26 (task 72): not in code (no downloads). To try by hand: download the Bonsai 2 4B `Q2_0` GGUF
  from PrismML yourself, make a file `Modelfile` with one line `FROM ./<file>.gguf`, run
  `ollama create bonsai2-4b -f Modelfile`; if that works, `python -m keystone.bench --model bonsai2-4b --warm`.
  If `ollama create` refuses the `Q2_0` type, Ollama can't run it yet: note that here and skip it.*
- Agent "Stop" button for a running agent turn, plus a short history of agent actions (approved / refused / done)
  stored in the vault, never in a log file (answer to the GPA resolution).

## 2026-11-25 — What Connect IQ gives a widget on the FR165 (Builder, task 25b, from the API docs)
- Used: `ActivityMonitor.getInfo()` (steps, `activeMinutesDay`), `UserProfile.getProfile().restingHeartRate`,
  `SensorHistory.getBodyBatteryHistory` / `getStressHistory` (min/max/average since midnight),
  `UserProfile.getUserActivityHistory()` (sport, duration, distance; **no** average heart rate, so
  `workout_hr` is left out). Background service: `Background.registerForTemporalEvent` (≥ 5 min).
- Not offered to Connect IQ apps as far as the docs show: sleep score, sleep stages, HRV status.
  **To confirm on the owner's watch** (which values the glance actually sends).
- Sources: https://developer.garmin.com/connect-iq/api-docs/ (Toybox.SensorHistory,
  Toybox.UserProfile, Toybox.ActivityMonitor, Toybox.Background, Toybox.Communications).

## 2026-11-25 — Life Dashboard export format, read from its source (Builder, task 62)
- Repo github.com/owen282000/life-dashboard-companion-app, commit `a908d712c9d9baaa1a85477380b23593c0a71803`
  (2026-11-24), MIT. More > Export data shares `health_data_<YYYYMMDD_HHMMSS>.json|.csv` and
  `screen_time_<...>.json|.csv` (`screens/ld/ExportDataScreen.kt`, `screens/Formats.kt` `exportFileName`).
- JSON = the webhook payload (`docs/webhook.md`): UTC times, `timezone` (IANA), `daily_totals` (Health
  Connect's own deduplicated steps per local day), `sleep` (`session_end_time`, `duration_seconds`, `stages`),
  `resting_heart_rate` (`bpm`), `heart_rate_variability` (`heart_rate_variability_millis`, RMSSD), `steps`
  (`count`, or `bucket_start` + `total` when bucketed), `screen_time` (`date`, `apps[name, package, minutes]`).
- CSV = `DataExportCsv.kt`: header `data_type,uuid,date,time,start_time,end_time,session_end_time,source,`
  then the other fields A–Z; one row per record; nested values (stages, apps) as JSON in the cell; no `timezone`.
- Our reader: `keystone/life_dashboard.py` (sleep = asleep stages of the longest session ending that day).

## 2026-11-24 — Scan: Qualcomm runtime for the Snapdragon NPU, Perplexity goes local, Google Fit closes (Researcher)
- Qualcomm **GenieX** (docs dated 20 Nov): runs GGUF models through llama.cpp on the Snapdragon's CPU, GPU
  or **Hexagon NPU**, ships for Windows ARM64, and `geniex serve` gives a local OpenAI-compatible server.
  The page says nothing about accounts or telemetry. → Possible way to beat our 5–6 s CPU replies on the
  laptop; must check what it sends home before we rely on it. https://geniex.aihub.qualcomm.com/en/run/cli/reference
- Perplexity "Personal Computer" desktop app (help page 23 Nov): can run tasks with a local model (needs
  24 GB+ VRAM, or a 32 GB Mac; paid plans only); in Hybrid mode a "privacy gate" can mask data, keep a step
  local, refuse, or ask before protected files go to the cloud.
  → A big cloud player now sells "local + a gate". Our answer: runs on a normal laptop, no subscription,
  nothing to the cloud at all. https://perplexity.ai/help-center/en/articles/14659663-what-is-personal-computer
- SoloLLM (iOS local-AI app): an "offline only" switch, a **Network Log** of every request, and approval
  before any tool that changes something. → The "what went out" log suggested on 22 Nov is becoming a
  normal feature in this market. https://apps.apple.com/us/app/solollm-private-offline-ai/id6761718642
- Ars Technica review of the $4,400–7,000 Asus ProArt P16 (RTX Spark, 23 Nov): the reviewer warns about
  local agents deleting files, and scanning a day of email took ~5 min on a mid-size model.
  → Supports our approval gate and "Python does the heavy lifting" rule; local AI on big hardware is still
  slow and pricey. https://arstechnica.com/reviews/2026/11/review-the-asus-proart-p16-offers-a-glimpse-of-a-future-powered-by-local-ai
- Ollama 0.40.18 (24 Nov): Apple-Metal speed-ups for Inkling 2, bundled llama.cpp bumped to b12651,
  JetPack 5 dropped. → Nothing for the Snapdragon CPU; no need to update the laptop for this one.
  https://github.com/ollama/ollama/releases/tag/v0.40.18
- Inkling 2 Mini (Thinking Machines, 20 Nov, Apache 2.0): 26.4B total / 3.4B active, ~20 GB, weaker on
  multi-turn chat with many constraints. A GGUF for PCs needs llama.cpp ≥ ~b12540 (an 8 GB RTX card ran it
  at ~12 tok/s with partial offload), which 0.40.18 now bundles. → Too big for the key; a Base candidate
  on a gaming PC with 24 GB+ RAM, untested. https://bitsminds.com/news/thinking-machines-inkling-2-mini-open-weights-laptop ,
  https://github.com/ollama/ollama/pull/19826
- Google Fit closes at the end of 2026; the Google Health app replaces it and Health Connect is the bridge.
  → If the owner's phone data goes through Google Fit, it should move to Health Connect now; our Health
  Connect import plan is unaffected. https://bgr.com/2325941/what-to-do-with-your-old-google-fit-data
- Life Dashboard (Android, open source, free on GitHub/F-Droid or €4.99 on Play): reads 34 Health Connect
  types (incl. HRV, sleep stages), sends them to Home Assistant/MQTT/a webhook, or **exports JSON/CSV
  files**; backfill up to 5 years. → A free alternative to Health.md for file exports; later the Base
  could receive it on a LAN-only webhook. https://owen282000.com/life-dashboard/android
- Ghost Core: no new reviews, price changes or criticism since 22 Nov (coverage still repeats the spec
  sheet with no speed numbers). https://siagentnews.com/articles/a-19-year-old-s-startup-sells-a-screenless-home-computer-built-to-run-277023.html

Suggested tasks (Planner decides):
- Bench: try GenieX on the laptop (`geniex serve` with the same GGUF) against Ollama on CPU; first watch
  its network traffic (any calls home → don't use). Would be a new runtime → `needs-owner`.
- Question for the owner: does his phone still sync through Google Fit? If so, switch to Health Connect.

## 2026-11-23 — Scan: Health Connect's own export is plain SQLite, ChatGPT Health on Android, pricier local boxes (Researcher)
- Health Connect (Android 14+) has a built-in **Export now / Scheduled export** (daily, weekly, monthly): a ZIP
  with one **unencrypted SQLite file** `health_connect_export.db`, saved through a storage app (Drive, Dropbox,
  Nextcloud). Its tables are undocumented (meant for restore on another phone).
  → Enclave could read it with Python's built-in `sqlite3`: no Health.md purchase, no new dependency. But the
  file sits unencrypted in that storage app; tell the user to delete it after import.
  https://support.google.com/android/answer/15323271?hl=en-GB , https://docs.healthlog.dev/guides/import-health-connect ,
  https://github.com/DevSrijit/vitals
- ChatGPT Health now runs on Android and reads Health Connect (19 Nov, US first, gradual rollout).
  → The big cloud rival for "health trends" has arrived on the owner's platform; our pitch: same trends, data
  never leaves the key. https://blog.rudrakasturi.com/chatgpt-health-android-health-connect-update-us-rollout
- NVIDIA RTX Spark desktops (ASUS, MSI, Dell, Surface) went on sale 18 Nov from $4,399.99; no independent
  benchmarks yet; the author notes local inference alone doesn't make a machine private.
  → Local-AI boxes now cost more than Ghost Core; the Base on an old gaming PC is the cheap path.
  https://dev.to/paullovelace/nvidia-rtx-spark-desktops-are-here-a-4400-box-that-runs-120b-parameter-ai-models-at-home-3g81
- ByteFuture launched Olares One (RTX 5090 Mobile, 96 GB, open-source Olares OS, "local when it can, cloud
  when it must") and Oraki (keeps family files locally but reasons with cloud models), 19 Nov.
  → "Hybrid" is the common pattern; "nothing in the cloud by default" stays a clear difference.
  https://globenewswire.com/news-release/2026/11/19/3406773/0/en/bytefuture-debuts-two-personal-ai-devices-olares-one-and-oraki.html
- Sentient OS (YC launch, 23 Nov): open-source on-device assistant for 8 GB Macs; builds an overnight picture
  of your life in an **editable Markdown folder**; cloud "Sidekick" can use ChatGPT/Claude.
  → People like seeing and fixing what the AI knows. A "view / edit memory" screen inside the vault gives that
  without plaintext files. https://ycombinator.com/launches/WUE-sentient-os-on-device-ai-that-knows-you-and-takes-over-your-work
- Microsoft Aion 1.0 Instruct 2.3B (MIT, 32K context, tool calling, 8 languages, no Dutch); an optimised
  version becomes the Windows built-in small model by end of January 2027. New architecture, not in upstream
  llama.cpp/Ollama yet. → Possible fast helper (routing, summaries) on the Snapdragon later; watch for Ollama
  support. https://huggingface.co/microsoft/Aion-1.0-Instruct-2.3B
- OVH Olala-v1.0-mini-7A1B (19 Nov, Apache 2.0, ~1B active of 6.8B, includes Dutch, tool calling) needs a
  custom llama.cpp fork; behind Qwen3.5-4B on several benchmarks. → Not usable via Ollama yet; recheck later.
  https://huggingface.co/OVHaiLLM/Olala-v1.0-mini-7A1B
- Garmin's developer program: newly connected third-party apps generally get data only from the moment they
  connect, no history. → For past data the Garmin export (already supported) stays the way in.
  https://futurefive.com.au/story/wellness-project-launches-garmin-connect-integration
- Ghost Core: no new reviews or news since yesterday's entry.

Suggested tasks (Planner decides):
- Health import: read Health Connect's own `Health Connect.zip` for steps, sleep and resting HR. Load the `.db`
  straight from the ZIP into memory (`sqlite3.Connection.deserialize`, Python 3.11+), never onto disk. The owner first: is his phone on
  Android 14+, and can he share the table list (`.tables`) of a real export so we don't guess the schema?
- Later: add Aion 2.3B to the task 18 bench once Ollama can run it.

## 2026-11-22 — Weekly scan: Ghost sold out, a "server on a stick" rival, Garmin Personal API (Researcher)
- Ghost Core sold out in ~8 hours; shipping since 31 Oct, 3,000+ on the waitlist, the GPU it uses
  nearly doubled in price (~$1,700 → $3,200–3,500), few independent reviews yet.
  → Enclave Base reusing an old gaming PC sidesteps the GPU shortage; good pitch line.
  https://claryel.com/news
- Ghost claims: data encrypted so Ghost can't read it, a firewall checking every outgoing agent
  request (untested), auto model updates; voice runs in the phone app, not on the box.
  → Answer with a visible "what went out" log for agent tools; keep voice on-device when we add it.
  https://siagentnews.com/articles/a-19-year-old-s-startup-sells-a-screenless-home-computer-built-to-run-277023.html
- Companion (ci.computer) sells "Server on a Stick", a $120–240 USB installer that turns a spare
  x86 PC (16 GB+) into a home AI server (7B models), plus Core boxes from ~$3,000. Sign-in,
  updates and app catalog go through their cloud; Hub is a subscription.
  → Closest rival to the Base idea. Our difference: no account, and the Base stores nothing readable.
  https://ci.computer/core
- Ollama 0.40.16 (9 Nov) / 0.40.17 (10 Nov): CUDA 13.5 for Windows on ARM, Windows iGPU KV-cache
  fix, tool schemas keep extra JSON-schema keywords. Automatic parallel slots are MLX/Apple-only;
  other backends stay at 1 slot unless `OLLAMA_NUM_PARALLEL` is set.
  → Our "NUM_PARALLEL=2" idea for the 21 s agent-mode delay must be set explicitly on the laptop.
  https://freeanswers.io/ollama-0-40-17 (summary of the GitHub release notes)
- `qwen3.5:4b` in Ollama: one test (M1 Pro, Ollama 0.40.16) beat `gemma4:e4b` (0.89 vs 0.83 exact
  match, 15 s vs 69 s per question, 4 GB vs 9.5 GB). Thinking off: 6 s but more wrong citations.
  → Strong candidate to replace qwen3:4b-instruct-2507; measure on the Snapdragon CPU first.
  https://deepanseeralan.com/tech/labrador-answer-evals-part-4
- NVIDIA Nemotron 3.5 Bolt E4B 4GB (from Gemma 4 E4B, Q4_K_M): much better than Qwen3.5-4B on
  RelyToolBench (69 vs 38) but worse on Tau2 (52 vs 62); OpenMDW licence; tuned for NVIDIA GPUs.
  → Worth a try on the Base GPU later, not on the CPU key.
  https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB
- Garmin relaunched its developer program (21 Oct): a free, pull-only **Personal API key** made in
  Garmin Connect web settings (shown once) returns your own activity FIT + health JSON incl. HRV
  and Body Battery. New terms restrict onward sharing and want AI transparency/consent.
  → Could replace the manual export later, but it is a network call: off-by-default flag,
  `needs-owner`, and the owner should read the terms first. https://sensai.fit/blog/apps-that-work-with-garmin
- Garmin → Health Connect sends steps, heart rate, sleep stages, calories, weight, but **not** HRV,
  Body Battery, stress or VO2 max (same source). → The recovery idea (task 28 fields) must keep
  using the Garmin export, not Health Connect.
- Health.md (Android): the Play build is now subscription or lifetime with no free exports left;
  the F-Droid build is free and unlimited; it also exports JSON and takes Tasker/adb intents.
  → Our earlier "3 free exports" note is out of date; fits the owner's "stopgap only" answer.
  https://healthmd.app/docs/android
- Dutch privacy regulator (AP, 18–19 Nov) tested 6 AI glasses: one said an ambulance was coming
  when none was called; data went outside the EU without notice. It asks makers to block false
  claims of actions. → Exactly our task-0 bug class; the "no claimed action without a tool run"
  guard is now a regulator expectation. https://captaincompliance.com/education/dutch-ap-ai-smart-glasses-risks

Suggested tasks (Planner decides):
- Add `qwen3.5:4b` (thinking off and on) to the task 18 bench and compare first-words time and
  tool-call accuracy with qwen3:4b-instruct-2507 on the laptop.
- Try `OLLAMA_NUM_PARALLEL=2` in `key/start.ps1` (security-critical file → `needs-owner`) and
  measure agent-mode first words.
- "What went out" log: list every network request an agent tool made this session (answer to
  Ghost's agent firewall).
- Later, behind a flag: Garmin Personal API pull (token in the vault), after the owner reads the terms.

## 2026-11-22 — Agent mode is slow to start (~21 s vs ~3 s in chat) (Builder, task 0)
The owner measured on the laptop (qwen3:4b, CPU): first words ~21 s in agent mode, ~3 s in chat.
Agent mode sends all tool descriptions, so the prompt is much longer. Likely cause + ideas (untested):
- Ollama keeps one prompt cache per loaded model slot. Chat and agent prompts differ from the very
  start, so each switch between modes throws away the cached work and re-reads the whole tool list.
  Try `OLLAMA_NUM_PARALLEL=2` (one slot per prompt) or always using the agent prompt.
- Shorten tool descriptions and parameter names; the 4B model reads every byte on CPU.
- Send only the tools a request needs (calendar words → calendar tools), like the task 23 router,
  but keep each tool set byte-identical so it stays cacheable.
- Measure with the planned `keystone.bench` (task 18) before and after.
- **Done in task 26 (Builder, 2026-11-24):** every tool description shortened (same 15 tools,
  same names and parameters) and an empty `"required": []` left out. Tool list as compact JSON
  (the way Ollama puts it in the prompt): **4251 → 3304 bytes (−22%)**; with spaces 4515 → ~3560.
  Most of what is left (~2600 bytes) is the fixed JSON frame of 15 tools, not words, so reaching
  −30% needs fewer tools (e.g. drop `remember` now that memory is automatic, fold `where_am_i`
  into `activity_today`), see 26b. `tests/test_tool_list_size.py` keeps a 3350-byte budget and
  checks the list + system prompt are byte-identical between calls. Real speed-up: The owner
  measures on the laptop.
- **Done in task 26b (Builder, 2026-11-25):** `remember` dropped (automatic memory after every
  message saves facts; the terminal now does that step too) and `where_am_i` folded into
  `activity_today`. 15 → 13 tools, **4251 → 2971 bytes (−30.1%)**. Budget in the test is now
  70% of 4251 (2975 bytes).

## 2026-11-22 — Android Health Connect CSV export (Builder, for health import part 3)
- Picked **Health.md** (Play Store `com.healthmd.android`, source github.com/CodyBontecou/health-md-android):
  local-first, no account, no health-data cloud, exports to a phone folder. Its CSV format is
  published in the repo (`docs/export-contract/samples/android-full-day-granular.csv`), so we
  parse a documented format instead of guessing. Cost: 3 free manual exports, then a one-time
  in-app purchase (no subscription).
- CSV: header `Date,Category,Metric,Value,Unit,Timestamp`, one row per daily value; rows with a
  `Timestamp` are single samples (HR readings, sleep stages). We use `Sleep / Total Duration`
  (seconds, time asleep without awake), `Activity / Steps` (count), `Heart / Resting Heart Rate` (bpm).
- Alternatives seen: Health Data Export (`com.teqxnology.healthdataexport`, free, CSV/Sheets, but
  its CSV columns are not documented), Health Analytics (CSV/JSON), Heartwood (F-Droid, CSV/JSON),
  kas-cor/healthconnect-export (GitHub releases, daily JSON/CSV).
- Garmin Connect can write into Health Connect, so the same days may also arrive from the Garmin
  export; the file imported last wins for that day.

## 2026-11-22 — Garmin workout + Body Battery fields (Builder, for task 4d)
- The export's daily summary `UDSFile_*.json` has, per day: `moderateIntensityMinutes`,
  `vigorousIntensityMinutes` (the same numbers as the watch's intensity minutes) and
  `bodyBattery.bodyBatteryStatList`, a list of `{bodyBatteryStatType, statsValue, statTimestamp}`
  with types `HIGHEST`, `LOWEST` and `ENDOFDAY` (more types may exist; we ignore them).
- We store `vigorous_min`, `moderate_min`, `body_battery_low` and `body_battery_high` in the
  `health` day summaries. Today's `HIGHEST` is roughly how far you recharged overnight.
- Recovery rule: yesterday ≥ 30 vigorous minutes and (last night < 6 h sleep or today's Body
  Battery peak < 50). Thresholds are guesses to tune on real data; trends only, no diagnosis.
- Not yet checked on a real export from the owner's Garmin watch; old exports without these
  fields still import. Training Effect / load are per activity (FIT), not in UDSFile.
- Sources: https://raw.githubusercontent.com/adam1brownell/garmin_data/main/garmin_functions.py
  (parses UDSFile `bodyBattery`), https://github.com/abrander/garmin-connect/blob/master/DailySummary.go

## 2026-11-22 — Garmin FIT files (Builder, for health import part 2)
- The export's `DI-Connect-Uploaded-Files/UploadedFiles_0-_PartN.zip` hold thousands of FIT
  files: workouts *and* small daily wellness files (Garmin support: "there may be thousands
  of small wellness files"). The same files sit on the watch over USB in `GARMIN/Monitor`
  and `GARMIN/Sleep`. Garmin also offers "export a day's wellness FIT files" in Account settings.
- FIT layout: header (12 or 14 bytes, `.FIT` at byte 8, data size at byte 4), records, 2-byte CRC.
  Record header bit 6 = definition, bit 5 = developer fields, bit 7 = compressed timestamp
  (local type in bits 5–6, 5-bit seconds offset). Times are seconds since 1989-12-31 UTC.
- Messages we use: `file_id` (0, field 0 type: 4 = activity → skipped), `monitoring_info`
  (103, field 0 local_timestamp → UTC offset), `monitoring` (55: field 3 cycles = steps when
  field 5 activity_type is running 1 / walking 6, counted up through the day),
  `monitoring_hr_data` (211: field 1 today's resting HR, field 0 7-day average),
  `sleep_level` (275: field 0 level 0 unmeasurable, 1 awake, 2 light, 3 deep, 4 rem).
- Not handled yet: `cycles_16`/`timestamp_16` compact monitoring records (some watches use
  them for most of the day), so FIT step counts may be low; that's why JSON summaries win.
- Sources: https://developer.garmin.com/fit/protocol/ ,
  https://selfsync.c100k.eu/fit-file-format/monitoring-hr-data ,
  https://github.com/tjwallace/fit/blob/master/lib/fit/file/definitions.rb ,
  https://support.garmin.com/en-US?faq=mZi3iyunkt3VSzheytHbz7

## 2026-11-22 — Garmin Connect data export format (Builder, for health import)
- Request at Garmin account → Data Management → Export Your Data; arrives as a zip with a
  `DI_CONNECT/` folder. Daily summaries: `DI-Connect-Aggregator/UDSFile_<from>_<to>.json`;
  sleep: `DI-Connect-Wellness/<from>_<to>_<profileId>_sleepData.json`; activities as FIT
  files in `DI-Connect-Uploaded-Files/UploadedFiles_0-_PartN.zip` (zips inside the zip).
- Both JSON files are a top-level list, one object per day. UDSFile: `calendarDate` (a string,
  or `{"date": ...}` in older exports), `totalSteps`, `restingHeartRate` (some days only
  `currentDayRestingHeartRate`). sleepData: `calendarDate`, `deepSleepSeconds`,
  `lightSleepSeconds`, `remSleepSeconds`, `awakeSleepSeconds`, timestamps in GMT; nights
  Garmin couldn't measure have no stage seconds.
- Sources: https://blog.runalyze.com/allgemein-en/import-your-garmin-history ,
  https://github.com/tintin305/GarminSleepAnalytics , https://xgarrido1.gitlab.io/garmin_data

## 2026-11-21 — starting point
- Ghost AI "Core": personal AI computer (RTX PRO 4000, 64 GB RAM, 1 TB), always-on local
  agent, 50+ integrations incl. wearables, cameras, home devices, screen history, own browser.
  Launch video: https://www.youtube.com/watch?v=3_Q8J9cUlug (Oct 2026). Priced ~$3,499.
- Current laptop model: qwen3:4b-instruct-2507 (q4_K_M) via Ollama; embeddings nomic-embed-text.
