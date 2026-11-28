"""Task 9: hardware detection + model picker, with fake hardware profiles (no real GPU needed)."""
import os

from keystone import hardware, models_catalog as mc
from keystone.vault import Vault
from test_pin_sensitive import _server

IDS = {m["id"] for m in mc.CATALOG}


def hw(ram, vram=0.0, gpu=None, unified=False):
    return {"ram_gb": ram, "gpu": gpu, "vram_gb": vram, "unified": unified}


def test_big_ram_and_mid_gpu_gets_the_120b_with_experts_in_ram():
    p = hardware.pick(hw(63.7, 16, "NVIDIA GeForce RTX 4080"))
    assert p["id"] == "gpt-oss:120b" and p["experts_in_ram"] is True
    assert hardware.pick(hw(63.7, 12))["id"] == "gpt-oss:120b"


def test_64gb_ram_but_small_gpu_gets_the_30b_moe():
    p = hardware.pick(hw(63.7, 8))
    assert p["id"] == "qwen3:30b-a3b" and p["experts_in_ram"] is True


def test_32gb_ram_gets_the_30b_moe():
    assert hardware.pick(hw(31.7))["id"] == "qwen3:30b-a3b"
    p = hardware.pick(hw(31.7, 24, "RTX 4090"))
    assert p["id"] == "qwen3:30b-a3b" and p["experts_in_ram"] is False   # fits on the card


def test_16gb_ram_uses_the_largest_dense_model_on_the_card():
    assert hardware.pick(hw(15.6, 12))["id"] == "qwen3:14b"
    assert hardware.pick(hw(15.6, 8))["id"] == "qwen3:8b"
    assert hardware.pick(hw(15.6, 4))["id"] == mc.DEFAULT_MODEL


def test_snapdragon_laptop_without_gpu_keeps_the_4b():
    p = hardware.pick(hw(15.6))
    assert p["id"] == mc.DEFAULT_MODEL and "processor" in p["why"]


def test_unknown_hardware_falls_back_to_the_default():
    p = hardware.pick(hw(None))
    assert p["id"] == mc.DEFAULT_MODEL and "Couldn't read" in p["why"]


def test_apple_silicon_counts_shared_memory_once():
    assert hardware.pick(hw(63.7, unified=True))["id"] == "qwen3:30b-a3b"   # 64 GB can't hold 65 GB
    assert hardware.pick(hw(127.6, unified=True))["id"] == "gpt-oss:120b"
    assert hardware.pick(hw(24, unified=True))["id"] == "qwen3:14b"
    assert hardware.pick(hw(16, unified=True))["id"] == "qwen3:8b"
    assert hardware.pick(hw(8, unified=True))["id"] == mc.DEFAULT_MODEL


def test_every_pick_is_in_the_catalog_and_has_a_reason():
    for ram in (None, 8, 16, 24, 32, 48, 64, 128):
        for vram in (0, 4, 8, 12, 16, 24):
            for unified in (False, True):
                p = hardware.pick(hw(ram, vram, unified=unified))
                assert p["id"] in IDS and p["why"] and p["family"]


def test_parse_nvidia_smi_takes_the_biggest_card():
    out = "NVIDIA GeForce RTX 3060, 12288\nNVIDIA GeForce GTX 1050, 2048\n"
    assert hardware.parse_nvidia_smi(out) == ("NVIDIA GeForce RTX 3060", 12.0)
    assert hardware.parse_nvidia_smi("") == (None, 0.0)
    assert hardware.parse_nvidia_smi("garbage\nNVIDIA, n/a") == (None, 0.0)


def test_detect_without_nvidia_smi_reports_no_gpu(monkeypatch):
    hardware._nvidia.cache_clear()
    monkeypatch.setattr(hardware.shutil, "which", lambda name: None)
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    monkeypatch.setattr(mc, "total_ram_gb", lambda: 15.6)
    try:
        assert hardware.detect() == {"ram_gb": 15.6, "gpu": None, "vram_gb": 0.0, "unified": False}
    finally:
        hardware._nvidia.cache_clear()


def test_catalog_marks_exactly_one_best_fit():
    c = mc.catalog(mc.DEFAULT_MODEL, hw=hw(31.7, 8, "RTX 3070"))
    assert c["best_fit"]["id"] == "qwen3:30b-a3b"
    assert [m["id"] for m in c["models"] if m["best_fit"]] == ["qwen3:30b-a3b"]
    assert c["hardware"]["gpu"] == "RTX 3070" and c["ram_gb"] == 31.7


def test_models_route_shows_hardware_and_best_fit(tmp, monkeypatch):
    monkeypatch.setattr(hardware, "detect", lambda: hw(15.6))
    app, srv, call = _server(tmp, monkeypatch)
    try:
        app.vault = Vault(os.path.join(tmp, "v.db"), "1234")
        r = call("/api/models")[1]
        assert r["best_fit"]["id"] == mc.DEFAULT_MODEL
        assert r["hardware"] == hw(15.6)
    finally:
        srv.shutdown()
        app.vault.close()


def test_window_shows_the_best_fit():
    html = open(os.path.join(os.path.dirname(__file__), "..", "keystone", "ui", "index.html"), encoding="utf-8").read()
    assert "function bestFitBox" in html and "Best fit for this computer" in html
