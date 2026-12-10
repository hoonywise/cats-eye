from pathlib import Path

import pytest

from cats_eye import paths


def test_default_home_on_windows():
    got = paths.default_home("win32", {"LOCALAPPDATA": r"C:\Users\pat\AppData\Local"}, Path("/x"))
    assert got == Path(r"C:\Users\pat\AppData\Local") / "cats-eye"


def test_default_home_on_a_mac():
    got = paths.default_home("darwin", {}, Path("/Users/pat"))
    assert got == Path("/Users/pat/Library/Application Support/cats-eye")


def test_default_home_elsewhere():
    assert paths.default_home("linux", {}, Path("/home/pat")) == Path(
        "/home/pat/.local/share/cats-eye"
    )


def test_environment_value_wins_and_option_wins_over_it(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CATS_EYE_HOME", str(tmp_path / "env"))
    assert paths.home() == tmp_path / "env" and (tmp_path / "env").is_dir()
    assert paths.home(str(tmp_path / "option")) == tmp_path / "option"


def test_files_inside_the_data_folder():
    base = Path("/data")
    assert paths.db_file(base) == base / "cats-eye.db"
    assert paths.logs_dir(base) == base / "logs"
    assert paths.lock_file(base) == base / "scheduler.lock"
    assert paths.output_dir(base, 7) == base / "output" / "7"


def test_windows_without_localappdata_is_refused():
    with pytest.raises(RuntimeError):
        paths.default_home("win32", {}, Path("/x"))


def test_a_relative_folder_comes_back_as_a_full_path(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    got = paths.home("data")
    assert got.is_absolute() and got.samefile(tmp_path / "data")
    monkeypatch.setenv("CATS_EYE_HOME", "from-env")
    got = paths.home()
    assert got.is_absolute() and got.samefile(tmp_path / "from-env")


def test_a_full_path_does_not_resolve_links(tmp_path: Path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    try:
        (tmp_path / "link").symlink_to(real, target_is_directory=True)
    except OSError:  # Windows lets only some accounts make links
        pytest.skip("this account cannot make a link")
    monkeypatch.chdir(tmp_path)
    assert paths.home("link") == Path.cwd() / "link"


def test_the_chosen_folder_is_a_full_path_and_is_not_created(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert paths.chosen_home("data") == Path.cwd() / "data"
    assert not (tmp_path / "data").exists()
