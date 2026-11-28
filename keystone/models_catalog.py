"""Models the user can put on the key for working offline.

The 4B model ships on the key and is the default. Everything else is an optional download
that goes onto the key once and then works offline. The list is sized so that *all* of it
fits on a 256 GB key together with Enclave itself (see KEY_USABLE_GB / RESERVED_GB).
Sizes are Ollama's download sizes (approximate; the Researcher agent should re-check tags
and sizes now and then). Downloads go through the local Ollama engine (web.App.download_model).
Users can also add any Ollama model name as a custom model.
"""
from __future__ import annotations

import ctypes
import os
import sys

DEFAULT_MODEL = "qwen3:4b-instruct-2507-q4_K_M"

KEY_USABLE_GB = 238      # a "256 GB" drive formats to ~238 GiB
RESERVED_GB = 15         # Enclave + Python + Ollama runtime, vault, health data, chats, headroom

GROUPS = ["Fast", "Balanced", "Smarter", "Bigger", "Coding", "Vision", "Largest", "Custom"]

# An Ollama model name: library ("qwen3:8b"), user ("user/model:tag") or Hugging Face
# ("hf.co/user/repo:Q4_K_M"). No spaces, no URLs with a scheme, max 150 characters.
import re as _re
_NAME = _re.compile(r"^(hf\.co/|huggingface\.co/)?[a-z0-9][a-z0-9._\-]*(/[A-Za-z0-9._\-]+){0,2}(:[A-Za-z0-9._\-]+)?$", _re.I)


def valid_name(name: str) -> bool:
    return bool(name) and len(name) <= 150 and bool(_NAME.match(name))

# id, family, size_gb, group, tags, blurb
_M = [
    (DEFAULT_MODEL, "Qwen3 4B", 2.5, "Fast", ["tools"], "Quick answers on any laptop. Comes with your key."),
    ("llama3.2:3b", "Llama 3.2 3B", 2.0, "Fast", ["tools"], "Smallest and quickest. Good for older laptops."),
    ("phi4-mini", "Phi-4 mini 3.8B", 2.5, "Fast", ["tools"], "Small model that is good at reasoning and maths."),
    ("gemma3:4b", "Gemma 3 4B", 3.3, "Fast", ["vision"], "Small model that can also read images and screenshots."),
    ("qwen3:8b", "Qwen3 8B", 5.2, "Balanced", ["tools", "thinking"], "A clear step up from the 4B, still quick on most laptops."),
    ("llama3.1:8b", "Llama 3.1 8B", 4.9, "Balanced", ["tools"], "Solid all-rounder, widely used."),
    ("granite3.3:8b", "Granite 3.3 8B", 4.9, "Balanced", ["tools"], "IBM's model, careful with documents and long text."),
    ("deepseek-r1:8b", "DeepSeek-R1 8B", 5.2, "Balanced", ["thinking"], "Thinks step by step before answering. Slower, more careful."),
    ("qwen3:14b", "Qwen3 14B", 9.3, "Smarter", ["tools", "thinking"], "Noticeably smarter. Best with 16 GB or more."),
    ("phi4:14b", "Phi-4 14B", 9.1, "Smarter", [], "Strong at reasoning and writing."),
    ("gemma3:12b", "Gemma 3 12B", 8.1, "Smarter", ["vision"], "Smarter model that also reads images."),
    ("gpt-oss:20b", "gpt-oss 20B", 14.0, "Smarter", ["tools", "thinking"], "Better at your files and calendar. Thinks before answering, so first words come later."),
    ("qwen3:30b-a3b", "Qwen3 30B-A3B", 19.0, "Bigger", ["tools", "thinking"], "Big model that only uses a small part per word, so it stays fairly quick."),
    ("gemma3:27b", "Gemma 3 27B", 17.0, "Bigger", ["vision"], "Google's largest open model; reads images too."),
    ("mistral-small3.2:24b", "Mistral Small 3.2 24B", 15.0, "Bigger", ["tools", "vision"], "Strong all-rounder from Mistral (Paris)."),
    ("qwen2.5-coder:7b", "Qwen2.5 Coder 7B", 4.7, "Coding", ["tools"], "Help with code, scripts and Excel formulas."),
    ("qwen3-coder:30b", "Qwen3 Coder 30B", 19.0, "Coding", ["tools"], "Much stronger coding help. Needs lots of memory."),
    ("qwen2.5vl:7b", "Qwen2.5-VL 7B", 6.0, "Vision", ["vision"], "Reads screenshots, photos of documents and charts."),
    ("gpt-oss:120b", "gpt-oss 120B", 65.0, "Largest", ["tools", "thinking"], "Near cloud-level quality. For a Base or a PC with 64 GB+ memory, not a laptop."),
]

_RAM_STEPS = [8, 12, 16, 24, 32, 48, 64, 96, 128]


def _min_ram(size_gb: float) -> int:
    need = size_gb + 4            # model + Windows + the window
    return next(r for r in _RAM_STEPS if r >= need)


CATALOG = [{"id": i, "family": f, "size_gb": s, "group": g, "tags": t, "blurb": b,
            "min_ram_gb": _min_ram(s), "default": i == DEFAULT_MODEL} for i, f, s, g, t, b in _M]


def total_ram_gb() -> float | None:
    """Total memory of this computer in GB, or None if it can't be read."""
    try:
        if sys.platform == "win32":
            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS(); m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return round(m.ullTotalPhys / 2**30, 1)
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except (AttributeError, ValueError, OSError):
        return None


def _fit(ram: float | None, m: dict) -> str | None:
    """'ok', 'tight' (runs but may be slow) or 'no' for this computer; None if unknown."""
    if ram is None or m.get("min_ram_gb") is None:
        return None
    if ram >= 0.95 * m["min_ram_gb"]:      # a "16 GB" laptop reports ~15.6
        return "ok"
    if ram >= m["size_gb"] + 1.5:
        return "tight"
    return "no"


def catalog(current: str | None, installed: list[str] | None = None,
            custom: list[str] | None = None, hw: dict | None = None) -> dict:
    from . import hardware              # here, not at the top: hardware imports this module
    hw = hw or hardware.detect()
    ram = hw.get("ram_gb")
    best = hardware.pick(hw)
    have = set(installed or []) | {DEFAULT_MODEL}
    models = []
    known = {m["id"] for m in CATALOG}
    extra = [{"id": c, "family": c, "size_gb": None, "group": "Custom", "tags": [],
              "blurb": "Added by you.", "min_ram_gb": None, "default": False, "custom": True}
             for c in dict.fromkeys(list(custom or []) + [i for i in (installed or []) if i not in known])
             if c not in known]
    for m in CATALOG + extra:
        models.append({**m, "in_use": m["id"] == current, "installed": m["id"] in have,
                       "fit": _fit(ram, m), "best_fit": m["id"] == best["id"]})
    used = RESERVED_GB + sum(m["size_gb"] for m in CATALOG if m["id"] in have)
    everything = RESERVED_GB + sum(m["size_gb"] for m in CATALOG)
    return {"ram_gb": ram, "hardware": hw, "best_fit": best, "current": current, "groups": GROUPS, "models": models,
            "storage": {"usable_gb": KEY_USABLE_GB, "used_gb": round(used, 1),
                        "all_models_gb": round(everything, 1)}}
