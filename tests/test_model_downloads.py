"""Model search/custom/download (Sam 2026-11-22). Downloads go through the local Ollama
engine's /api/pull; tests use a fake engine, no network."""
import os
import time
from pathlib import Path

from keystone import models_catalog as mc
from keystone.vault import Vault
from test_pin_sensitive import _server


class FakeEngine:
    def __init__(self, fail=False):
        self.installed = [mc.DEFAULT_MODEL]
        self.fail = fail

    def list_models(self):
        return list(self.installed)

    def pull(self, name, on_progress=None):
        for done in (0, 50, 100):
            on_progress and on_progress("pulling", done, 100)
            time.sleep(0.05)
        if self.fail:
            raise RuntimeError("pull model manifest: file does not exist")
        self.installed.append(name)


def test_valid_names():
    for ok in ("llama3.2:3b", "qwen3:8b", "phi4-mini", "user/model:tag", "hf.co/bartowski/Llama-3.2-3B-Instruct-GGUF:Q4_K_M"):
        assert mc.valid_name(ok), ok
    for bad in ("", "rm -rf /", "https://evil.example/x", "a b", "../x", "x" * 200, "llama3;ls"):
        assert not mc.valid_name(bad), bad


def _wait(app, name):
    for _ in range(100):
        if app.downloads[name]["state"] != "downloading":
            return app.downloads[name]
        time.sleep(0.02)
    raise AssertionError("download never finished")


def test_download_custom_and_switch(tmp, monkeypatch):
    app, srv, call = _server(tmp, monkeypatch)
    try:
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        app.llm = FakeEngine()
        assert call("/api/models/download", {"id": "not-in-list:1b"})[0] == 404   # add it first
        assert call("/api/models/custom", {"id": "https://x"})[0] == 400
        assert call("/api/models/custom", {"id": "smollm2:360m"})[1] == {"id": "smollm2:360m"}
        r = call("/api/models")[1]
        custom = [m for m in r["models"] if m["id"] == "smollm2:360m"][0]
        assert custom["group"] == "Custom" and custom["installed"] is False
        assert call("/api/models/download", {"id": "smollm2:360m"})[0] == 200
        assert call("/api/models/download", {"id": "llama3.2:3b"})[0] == 409     # one at a time
        d = _wait(app, "smollm2:360m")
        assert d["state"] == "done" and d["pct"] == 100
        r = call("/api/models")[1]
        assert [m for m in r["models"] if m["id"] == "smollm2:360m"][0]["installed"] is True
        assert r["downloads"]["smollm2:360m"]["state"] == "done"
    finally:
        srv.shutdown()
        app.vault.close()


def test_failed_download_reports_the_reason(tmp, monkeypatch):
    app, srv, call = _server(tmp, monkeypatch)
    try:
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        app.llm = FakeEngine(fail=True)
        assert call("/api/models/download", {"id": "llama3.2:3b"})[0] == 200
        d = _wait(app, "llama3.2:3b")
        assert d["state"] == "error" and "does not exist" in d["status"]
    finally:
        srv.shutdown()
        app.vault.close()


def test_window_has_search_custom_and_progress():
    html = open(os.path.join(os.path.dirname(mc.__file__), "ui", "index.html"), encoding="utf-8").read()
    assert 'id="modelSearch"' in html and 'id="customForm"' in html
    assert "/api/models/custom" in html and "/api/models/download" in html and 'className = "dl"' in html


def test_custom_model_form_is_behind_a_button():
    html = (Path(__file__).resolve().parents[1] / "keystone" / "ui" / "index.html").read_text(encoding="utf-8")
    assert 'id="addCustomBtn"' in html
    assert 'class="mcustom hidden" id="customForm"' in html
    assert "models-note" not in html
