import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from cats_eye import logs, paths


@pytest.fixture
def probe_logger() -> Iterator[logging.Logger]:
    logger = logging.getLogger("cats_eye.probe")
    yield logger
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)


def test_setting_up_twice_with_a_relative_folder_adds_one_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probe_logger: logging.Logger
):
    monkeypatch.chdir(tmp_path)
    home = paths.home("data")
    logs.setup(home, "probe")
    logs.setup(home, "probe")
    assert len(probe_logger.handlers) == 1
