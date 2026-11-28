"""Enclave Base preview: a static demo screen in the window. It must say it's a preview,
never call the backend, and never offer a working 'Pair' action yet."""
import os
import re

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "keystone", "ui", "index.html")


def _html():
    with open(UI, encoding="utf-8") as f:
        return f.read()


def test_base_button_and_sheet_exist():
    html = _html()
    assert 'id="baseBtn"' in html and 'id="baseSheet"' in html and 'id="closeBase"' in html
    sheet = html[html.index('id="baseSheet"'):html.index('id="settingsDrawer"')]
    assert "Preview" in sheet and "This screen is a preview" in sheet
    assert "Sample values" in sheet and "targets" in sheet          # no claims passed off as real
    assert re.search(r'<button class="btnp" disabled', sheet)        # Pair is not clickable


def test_base_preview_never_calls_the_backend():
    html = _html()
    block = html[html.index("// ---- Enclave Base preview"):html.index('$("modelBtn").onclick')]
    assert "api(" not in block and "fetch(" not in block


def test_base_preview_adds_no_external_resources():
    assert not re.search(r"""(src|href)=["']https?://""", _html())
