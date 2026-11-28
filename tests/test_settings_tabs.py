"""Settings has three tabs: General, Memory (What I remember) and Activity (What went out +
Agent log), so the General page doesn't scroll forever."""
import os
import re

HTML = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "keystone", "ui", "index.html"), encoding="utf-8").read()


def _pane(pid):
    m = re.search(r'<div class="spane[^"]*" id="%s".*?(?=<div class="spane|</div>\s*</aside>)' % pid, HTML, re.S)
    assert m, pid
    return m.group(0)


def test_three_tabs_and_their_contents():
    for t in ("stabGeneral", "stabMemory", "stabActivity"):
        assert f'id="{t}"' in HTML
    gen, mem, act = _pane("paneGeneral"), _pane("paneMemory"), _pane("paneActivity")
    assert 'id="mems"' in mem and 'id="mems"' not in gen
    assert 'id="netlog"' in act and 'id="actlog"' in act and 'id="actlog"' not in gen
    assert "<b>Model</b>" in gen and 'id="quitBtn"' in gen
    assert 'class="spane hidden" id="paneMemory"' in HTML and 'class="spane hidden" id="paneActivity"' in HTML
