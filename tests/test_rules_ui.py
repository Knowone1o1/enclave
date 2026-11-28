"""Task 7c: the window's Rules section talks to the 7a endpoints and only sends the sentence."""
import os
import re

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "keystone", "ui", "index.html")


def _html():
    with open(UI, encoding="utf-8") as f:
        return f.read()


def test_rules_section_is_in_the_memory_drawer():
    html = _html()
    drawer = html[html.index('id="drawer"'):html.index('id="modelsDrawer"')]
    for el in ("rulesList", "ruleForm", "ruleInput", "rulePreview", "ruleSummary", "rulePin", "ruleSave", "ruleMsg"):
        assert f'id="{el}"' in drawer


def test_rules_ui_uses_the_endpoints_and_sends_only_text_and_pin():
    html = _html()
    assert 'api("/api/rules")' in html                       # list
    assert 'api("/api/rules/preview", { text })' in html     # preview
    assert 'api("/api/rules", body)' in html                 # save
    # the save body is built from the typed sentence (+ PIN); never the previewed rule object
    assert "const body = { text: ruleText };" in html
    assert not re.search(r"api\(\"/api/rules\",[^)]*\brule\b\s*:", html)
    assert "loadRules();" in html.split("const openDrawer")[1].split("\n")[0]


def test_rules_ui_adds_no_external_resources():
    html = _html()
    assert not re.search(r"""(src|href)=["']https?://""", html)
