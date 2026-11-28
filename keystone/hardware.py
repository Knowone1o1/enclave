"""What this computer can run (backlog task 9).

`detect()` reads the memory (RAM) and the graphics card (GPU + its own memory, VRAM) of the
computer the key is plugged into. `pick()` turns that into one model from
`models_catalog.CATALOG` plus a plain-English reason. Everything stays on this computer: no
network, nothing written to disk. The table lives in `pick()` only, so it is easy to tune
once the benchmark numbers (task 18) exist.

Mixture-of-experts (MoE) models only use a small part of their weights per word, so the
"experts" can sit in normal RAM while the rest runs on the graphics card. That is why a big
RAM counts even with a mid-size graphics card.
"""
from __future__ import annotations

import functools
import platform
import shutil
import subprocess
import sys

from . import models_catalog


def parse_nvidia_smi(out: str) -> tuple[str | None, float]:
    """`nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits` → (name, GB).

    Several cards: the one with the most memory. Bad output → (None, 0.0)."""
    best: tuple[str | None, float] = (None, 0.0)
    for line in out.strip().splitlines():
        name, _, mib = line.rpartition(",")
        try:
            gb = round(float(mib.strip()) / 1024, 1)
        except ValueError:
            continue
        if name.strip() and gb > best[1]:
            best = (name.strip(), gb)
    return best


@functools.lru_cache(maxsize=1)
def _nvidia() -> tuple[str | None, float]:
    """Asked once per run: the graphics card doesn't change while Enclave is open."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None, 0.0
    try:
        r = subprocess.run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=3,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None, 0.0
    return parse_nvidia_smi(r.stdout) if r.returncode == 0 else (None, 0.0)


def detect() -> dict:
    """{ram_gb, gpu, vram_gb, unified} for this computer."""
    ram = models_catalog.total_ram_gb()
    if sys.platform == "darwin" and platform.machine() == "arm64":
        # Apple Silicon: the graphics part shares the normal memory ("unified memory").
        return {"ram_gb": ram, "gpu": "Apple graphics (shares the memory)", "vram_gb": 0.0,
                "unified": True}
    gpu, vram = _nvidia()
    return {"ram_gb": ram, "gpu": gpu, "vram_gb": vram, "unified": False}


def _family(model_id: str) -> str:
    return next(m["family"] for m in models_catalog.CATALOG if m["id"] == model_id)


def pick(hw: dict) -> dict:
    """The largest model that fits this computer.

    Returns {id, family, why, experts_in_ram}. `experts_in_ram` means: an MoE model whose
    expert weights should stay in RAM (llama.cpp `--n-cpu-moe`; Ollama splits layers between
    graphics card and RAM by itself)."""
    ram = hw.get("ram_gb") or 0.0
    vram = hw.get("vram_gb") or 0.0
    # "64 GB" computers report a bit less (~62.7), so the steps are a little under the label.
    if hw.get("unified"):
        # One memory for everything: Windows/macOS + the model must fit in it together.
        if ram >= 90:
            return _out("gpt-oss:120b", f"{ram:g} GB shared memory holds the largest model.", False)
        if ram >= 30:
            return _out("qwen3:30b-a3b", f"{ram:g} GB shared memory fits a 30B mixture-of-experts model.", False)
        vram = ram * 0.6            # what macOS lets the graphics part use, roughly
    else:
        if ram >= 60 and vram >= 12:
            return _out("gpt-oss:120b", f"{ram:g} GB memory + a {vram:g} GB graphics card: the "
                        "experts stay in memory, the rest runs on the card.", True)
        if ram >= 30:
            in_ram = vram < 20       # the whole 19 GB model doesn't fit on the card
            where = "experts in memory" if in_ram else "all on the graphics card"
            return _out("qwen3:30b-a3b", f"{ram:g} GB memory fits a 30B mixture-of-experts model "
                        f"({where}).", in_ram)
    for mid in ("qwen3:14b", "qwen3:8b"):          # largest dense model that fits on the card
        size = next(m["size_gb"] for m in models_catalog.CATALOG if m["id"] == mid)
        if vram >= size + 1.5:
            card = "shared memory" if hw.get("unified") else f"{vram:g} GB graphics card"
            return _out(mid, f"Fits on the {card}.", False)
    if not hw.get("ram_gb"):
        return _out(models_catalog.DEFAULT_MODEL, "Couldn't read this computer's memory, so "
                    "the small model that comes with your key.", False)
    return _out(models_catalog.DEFAULT_MODEL, "No large graphics card found, so the 4B model "
                "that runs well on the processor.", False)


def _out(model_id: str, why: str, experts_in_ram: bool) -> dict:
    return {"id": model_id, "family": _family(model_id), "why": why, "experts_in_ram": experts_in_ram}
