# Enclave

A private personal AI on a USB-C key. Local models via Ollama, an encrypted memory vault,
and an agent that asks before it acts. Unplug it and nothing is left behind.

## Run it (Windows)
```powershell
python -m pip install -r requirements.txt
ollama pull qwen3:4b-instruct-2507-q4_K_M
ollama pull nomic-embed-text
python -m keystone          # opens the app window
python -m keystone --cli    # terminal version
```
On the key, `start.ps1` gives the engine 2 slots (`"ollama_parallel": 2` in `config.json`) so
chat and agent mode each keep their cached prompt. When you run Ollama yourself, do the same
before starting it: `$env:OLLAMA_NUM_PARALLEL = 2; ollama serve` (quit the Ollama tray app first).

## Build a portable key
```powershell
.\make_key.ps1 -Target E:\
# then on any Windows PC: E:\Start-Enclave.bat
```

## Tests
```
python -m pip install pytest
python -m pytest -q
```

Agents working on this repo: read `AGENTS.md` first.
