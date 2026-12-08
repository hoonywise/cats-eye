from pathlib import Path

import pytest


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data folder inside tmp_path, with CATS_EYE_HOME pointing at it."""
    folder = tmp_path / "cats-eye-home"
    monkeypatch.setenv("CATS_EYE_HOME", str(folder))
    return folder
