"""Task 19: the window works on a phone screen (390 px wide). Layout only: these tests read
index.html and check the phone rules are there, without a browser, a model or the network."""
import os
import re

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "keystone", "ui", "index.html")


def _html():
    with open(UI, encoding="utf-8") as f:
        return f.read()


def _phone_css():
    """The body of the `@media (max-width: 600px)` block added for task 19."""
    html = _html()
    start = html.index("/* ---- phone-friendly window (task 19)")
    block = html[start:html.index("</style>", start)]
    m = re.search(r"@media \(max-width: 600px\) \{(.*)\}\s*$", block, re.S)
    assert m, "phone media block missing"
    return m.group(1)


def test_viewport_meta_so_phones_dont_zoom_out():
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in _html()


def test_tap_targets_are_44px():
    css = _phone_css()
    assert re.search(r"\.iconbtn \{[^}]*width: 44px; height: 44px", css)
    assert re.search(r"\.footbtn \{[^}]*height: 44px", css)


def test_inputs_are_16px_so_phones_dont_zoom_on_focus():
    css = _phone_css()
    assert re.search(r"textarea \{[^}]*font-size: 16px", css)
    assert re.search(r"\.rules input[^{]*\{[^}]*font-size: 16px", css)


def test_input_bar_sits_at_the_bottom_above_the_home_bar():
    css = _phone_css()
    assert re.search(r"footer \{[^}]*env\(safe-area-inset-bottom\)", css)
    assert "100dvh" in _html()                       # browser bars don't cover the input


def test_drawers_become_bottom_sheets_above_the_side_panels():
    css = _phone_css()
    assert re.search(r"\.drawer \{[^}]*top: auto;[^}]*transform: translateY\(105%\)", css)
    assert re.search(r"\.drawer\.open \{ transform: none; \}", css)
    assert re.search(r"\.drawer \{ z-index: 9; \}", css) and re.search(r"\.scrim \{ z-index: 8; \}", css)


def test_header_keeps_ideas_and_lock_on_screen():
    css = _phone_css()
    assert "flex-wrap: nowrap" in css
    assert re.search(r"header \.modelBtn \{[^}]*min-width: 72px", css)
    assert "#baseBtn" in css                           # the desktop-only preview button is hidden


def test_opening_a_drawer_closes_the_chats_panel():
    html = _html()
    assert 'const closeDrawer = () => { $("app").classList.remove("side-open");' in html


def test_phone_layout_adds_no_external_resources():
    html = _html()
    assert not re.search(r"""(src|href)=["']https?://""", html)
    assert "@import" not in html and "url(http" not in html
