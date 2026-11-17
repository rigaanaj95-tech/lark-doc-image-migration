import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


@pytest.fixture(autouse=True)
def forbid_real_cli(monkeypatch):
    import subprocess
    import time

    def fail(*args, **kwargs):
        pytest.fail("the test attempted to launch a real subprocess")

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(time, "sleep", lambda _: None)
