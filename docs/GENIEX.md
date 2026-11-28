# Trying GenieX (Snapdragon NPU) against Ollama

GenieX is Qualcomm's tool for running GGUF models on the Snapdragon's CPU, GPU or Hexagon NPU.
`geniex serve` starts a local server that speaks the OpenAI chat API. If it answers faster than
Ollama on the CPU (~5–6 s per reply), Enclave could use it later. **The app does not use it yet**;
this page only measures it. (Task 61, from `docs/RESEARCH.md` 2026-11-24.)

The exact install steps and flags change between GenieX versions: follow Qualcomm's own
instructions for installing, and use `geniex --help` / `geniex serve --help` for the flags.

## 1. Install and serve the same model

1. Install GenieX on the laptop (Qualcomm's instructions for Windows on Snapdragon).
2. Serve the **same GGUF** that Ollama uses (`qwen3:4b-instruct-2507`), so the comparison is fair.
   Ollama keeps its model files under `%USERPROFILE%\.ollama\models\blobs`; the biggest
   `sha256-…` file of that model is the GGUF.
3. Start the server on this computer only, e.g. `geniex serve ...` and note the address it prints
   (something like `http://127.0.0.1:<port>`). If it has a host option, use `127.0.0.1`, never
   `0.0.0.0`.

## 2. First: watch its network traffic (before any real use)

Promise 2 says nothing goes to the cloud. Before trusting GenieX:

1. Open **Resource Monitor** (`resmon` in the Start menu) → **Network** tab → tick the GenieX
   process in "Processes with Network Activity". Or in an admin PowerShell: `netstat -b -n 5`.
2. Start `geniex serve` and send it one bench run (step 3).
3. Look at **Network Activity / TCP Connections** for that process. Connections to
   `127.0.0.1` are fine (that's the bench). **Any connection to an outside address** (a licence
   check, telemetry, an update check) → **stop: we don't use it.** Write what you saw in
   `docs/RESEARCH.md`.

## 3. Run the bench against both

```powershell
cd <enclave folder>
# Ollama (as before)
python -m keystone.bench --model qwen3:4b-instruct-2507
python -m keystone.bench --compare
# GenieX: put the address it printed + /v1, and the model name it serves
python -m keystone.bench --model <name> --openai-url http://127.0.0.1:<port>/v1
```

The bench sends only fixed made-up prompts (nothing from the vault). `--openai-url` refuses any
address that isn't this computer before sending anything.

What the numbers mean for GenieX: **first words** is our own clock; **reading** = prompt tokens ÷
time to first words; **writing** = answer tokens ÷ the time after the first words (OpenAI-style
servers don't report their own timings, so these are a little rougher than Ollama's). **tool
calls** = how many of the same 5 tool prompts it got right. If the server doesn't support tools,
that shows as 0/5.

## 4. Write it down

Paste both outputs into `docs/RESEARCH.md` with the date, GenieX version, which unit it ran on
(CPU / GPU / NPU) and what the network check showed.
