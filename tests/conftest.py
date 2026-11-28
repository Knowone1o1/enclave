"""Shared test fixtures."""
import gc
import tempfile

import pytest


@pytest.fixture
def tmp():
    """A temporary folder that is removed after the test.

    gc.collect() first: sqlite connections sit in a reference cycle (their
    statement cache), so they are only closed by the garbage collector.
    Windows can't delete a file that is still open, so without this the
    folder cleanup fails there ("file is being used by another process").
    """
    with tempfile.TemporaryDirectory() as d:
        yield d
        gc.collect()


@pytest.fixture(autouse=True)
def no_real_laptop_probe(monkeypatch):
    """Tests never read the real laptop (foreground app, Wi-Fi). On Windows the real probe would
    also add the 'turn on laptop activity' idea and change expected idea lists."""
    import keystone.activity as act
    monkeypatch.setattr(act, "default_probe", lambda: act.NullProbe())
