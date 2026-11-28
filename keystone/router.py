"""Picks which model role handles a request: fast, smart or vision."""
from __future__ import annotations

import re

SMART_HINTS = re.compile(
    r"\b(plan|schedule|organi[sz]e|compare|analy[sz]e|summari[sz]e|write|draft|explain why|"
    r"step[- ]by[- ]step|find|search|file|folder|calendar|meeting|event|remind)\b",
    re.I,
)


def route(text: str, has_image: bool = False, override: str | None = None) -> str:
    if override:
        return override
    if has_image:
        return "vision"
    if len(text) > 400 or SMART_HINTS.search(text):
        return "smart"
    return "fast"
