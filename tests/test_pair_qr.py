"""Task 49a2: the Pair phone box draws the `qr` text from /api/phone/offer as a QR picture,
with a small encoder written in plain JS inside index.html (no library, CSP unchanged)."""
import json
import os
import re
import shutil
import subprocess

import pytest

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "keystone", "ui", "index.html")
START, END = "// ---- QR encoder", "// ---- end QR encoder"
PAIR = "enclave://pair?h=192.168.1.23&p=8443&c=123456&f=" + "a1b2c3d4" * 8


def _html():
    with open(UI, encoding="utf-8") as f:
        return f.read()


def test_page_has_encoder_and_canvas_hook():
    html = _html()
    assert START in html and END in html and "function qrMatrix(text)" in html
    assert re.search(r'<canvas id="pairQr"', html)
    box = html[html.index('id="pairBox"'):html.index('id="pairMsg"')]
    assert 'id="pairQr"' in box                                    # under the code, in Pair phone
    assert 'drawQr($("pairQr"), r.qr)' in html                     # drawn from the offer's qr text


def test_encoder_uses_no_library_or_network():
    block = _html().split(START, 1)[1].split(END, 1)[0]
    for bad in ("fetch(", "api(", "import ", "require(", "<script", "http"):
        assert bad not in block


def _run_encoder(texts):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed; the encoder is checked in the browser instead")
    block = _html().split(START, 1)[1].split(END, 1)[0]
    js = (START + block + "\nconst out = {};\nfor (const t of " + json.dumps(texts) + ") {\n"
          "  try { out[t] = qrMatrix(t).map((r) => r.map((d) => (d ? 1 : 0))); } catch (e) { out[t] = String(e.message); }\n"
          "}\nconsole.log(JSON.stringify(out));\n")
    res = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _format_ok(m):
    """Read the 15 format bits next to the top-left finder: level M and a valid BCH code."""
    bits = [m[i][8] for i in (0, 1, 2, 3, 4, 5, 7)] + [m[8][8], m[8][7]] + [m[8][i] for i in (5, 4, 3, 2, 1, 0)]
    f = int("".join(map(str, bits[::-1])), 2) ^ 0x5412      # bit 0 is first in the list above
    data, rem = f >> 10, f >> 10
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return (data << 10 | rem) == f and (data >> 3) == 0       # level M = 00


def _finder_ok(m, x0, y0):
    for dy in range(7):
        for dx in range(7):
            d = max(abs(dx - 3), abs(dy - 3))
            if m[y0 + dy][x0 + dx] != (0 if d == 2 else 1):
                return False
    return True


def test_encoder_makes_valid_looking_codes():
    out = _run_encoder(["hi", PAIR, "x" * 213, "x" * 214])
    assert len(out["hi"]) == 21                                 # version 1
    assert len(out[PAIR]) == 45                                 # ~110 characters -> version 7
    assert len(out["x" * 213]) == 57                            # version 10 is the largest
    assert "too long" in out["x" * 214]
    for t in ("hi", PAIR, "x" * 213):
        m = out[t]
        n = len(m)
        assert all(len(row) == n for row in m)
        assert _finder_ok(m, 0, 0) and _finder_ok(m, n - 7, 0) and _finder_ok(m, 0, n - 7)
        assert [m[6][i] for i in range(8, n - 8)] == [1 - i % 2 for i in range(8, n - 8)]   # timing row
        assert m[n - 8][8] == 1                                 # the always-dark module
        assert _format_ok(m)
