"""Recovery code in the window, unlock side (task 6b-2b, docs/RECOVERY_KEY.md).

The window is plain HTML/JS, so these tests check the page text plus the exact API calls the
page makes, run against the real server with MockLLM (no model, no network)."""
import os
import re

from keystone.vault import Vault
from test_recovery_endpoints import _no_words_anywhere, _server

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "keystone", "ui", "index.html")


def _html():
    with open(UI, encoding="utf-8") as f:
        return f.read()


def _js():
    html = _html()
    return html[html.index("<script>"):]


def test_new_screens_exist():
    html = _html()
    for el in ("forgotPin", "recover", "recWords", "recPin", "recBtn", "recErr",
               "words", "wordList", "wordsDone", "askA", "askB", "wordsOk",
               "rotate", "rotateBtn", "rotateSkip", "rotateNewCode"):
        assert f'id="{el}"' in html, el
    assert '"recover", "words", "rotate"' in html          # registered as screens


def test_no_copy_or_print_and_no_storage():
    js = _js()
    rec = js[js.index("// ---------- recovery code, unlock side"):js.index('$("showPin").onclick')]
    for bad in ("navigator.clipboard", "window.print", "execCommand", "localStorage", "sessionStorage"):
        assert bad not in rec, bad
    assert '$("wordList").addEventListener("copy", (e) => e.preventDefault())' in js
    css = _html().split(".words {")[1].split("}")[0]
    assert "user-select: none" in css


def test_words_are_asked_back_and_cleared():
    js = _js()
    show = js[js.index("function showWords"):js.index('$("wordList").addEventListener')]
    assert "wordsDone" in show and "askA" in show and "askB" in show
    assert "list.replaceChildren()" in show and 'words.fill("")' in show
    # the two asked words are always different (one from each half)
    assert "Math.floor(Math.random() * 12), b = 12 +" in show


def test_window_calls_the_6b2a_endpoints():
    js = _js()
    assert 'api("/api/recovery/new", { pin })' in js                  # new vault + "new code"
    assert 'api("/api/recover", { words: words.join(" "), pin })' in js
    assert 'api("/api/vault/rotate", words ? { pin, words: words.join(" ") } : { pin })' in js
    assert not re.search(r"""(src|href)=["']https?://""", _html())


def test_first_run_flow_gives_words_once(tmp, monkeypatch):
    """What the page does on a new vault: unlock, then ask for the code with the same PIN."""
    app, srv, call = _server(tmp, monkeypatch)
    try:
        assert app.state()["first_run"]
        status, _ = call("/api/unlock", {"pin": "2468"})
        assert status == 200
        status, r = call("/api/recovery/new", {"pin": "2468"})
        assert status == 200 and len(r["words"]) == 24
        assert app.vault.has_recovery()
        _no_words_anywhere(tmp, r["words"])
    finally:
        app.lock()
        srv.shutdown()


def test_forgot_pin_then_rotate_keeps_the_same_words(tmp, monkeypatch):
    """What the page does after "Forgot your PIN?": recover, then rotate with the typed words."""
    v = Vault(os.path.join(tmp, "vault.db"), "1234")
    v.add("I live in Leiden")
    words = v.new_recovery_code()
    v.close()
    app, srv, call = _server(tmp, monkeypatch)
    try:
        status, st = call("/api/recover", {"words": " ".join(words), "pin": "9999"})
        assert status == 200 and st["rotate_offer"] and not st["locked"]
        status, r = call("/api/vault/rotate", {"pin": "9999", "words": " ".join(words)})
        assert status == 200 and r["words"] is None              # same code keeps working
        app.lock()
        v = Vault.open_with_recovery(os.path.join(tmp, "vault.db"), words, "5555")
        assert any("Leiden" in m.text for m in v.all())
        v.close()
        _no_words_anywhere(tmp, words)
    finally:
        app.lock()
        srv.shutdown()


def test_pin_screen_is_reset_after_lock_and_demo_exit():
    """Reviewer on #104: after Lock (or leaving the demo) the PIN screen must not keep the
    first-run text, and "Forgot your PIN?" must show again."""
    js = _js()
    helper = js[js.index("function pinScreen(first)"):js.index("async function boot()")]
    assert '$("forgotPin").classList.toggle("hidden", first)' in helper
    assert '$("unlockBtn").textContent = first ? "Create vault" : "Unlock"' in helper
    assert "firstRun = first;" in helper
    lock = js[js.index('$("unlockErr").textContent = "";\n    $("unlockBtn").disabled = false;'):]
    assert lock.index("pinScreen(false)") < lock.index("};")
    assert 'showDemo(false); $("pin").value = ""; pinScreen(!!st.first_run);' in js
    # every way back to the PIN screen goes through the helper (except the boot error fallback)
    assert js.count('show("unlock")') == 3   # pinScreen itself, "Back" from Forgot PIN, boot error
