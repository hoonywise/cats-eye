from collections.abc import Iterator
from pathlib import Path

import keyring
import keyring.backend
import keyring.errors
import pytest

from tests import helpers


@pytest.fixture(autouse=True)
def _close_schedulers() -> Iterator[None]:
    """Close every scheduler a test made with `scheduler_with`, so none leaves a check running or
    its database connection open."""
    yield
    helpers.close_schedulers()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data folder inside tmp_path, with CATS_EYE_HOME pointing at it."""
    folder = tmp_path / "cats-eye-home"
    monkeypatch.setenv("CATS_EYE_HOME", str(folder))
    folder.mkdir()
    return folder


class FakeKeyring(keyring.backend.KeyringBackend):
    """An in-memory password store; `stored` is keyed by (service, name)."""

    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.stored: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.stored.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.stored[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.stored:
            raise keyring.errors.PasswordDeleteError("not stored")
        del self.stored[(service, username)]


class FakeKeyringWithPersist(FakeKeyring):
    """Like the Windows store: it has a `persist` setting."""

    def __init__(self) -> None:
        super().__init__()
        self.persist = "session"


class FailingKeyring(keyring.backend.KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def get_password(self, service: str, username: str) -> str | None:
        raise keyring.errors.KeyringError("broken")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise keyring.errors.KeyringError("broken")

    def delete_password(self, service: str, username: str) -> None:
        raise keyring.errors.KeyringError("broken")


class RaisingKeyring(keyring.backend.KeyringBackend):
    """A password store that fails in its own words: a plain Exception, not one of keyring's own
    errors, as Windows Credential Manager fails through keyring (`pywintypes.error`). Its text
    stands for one that could echo a secret, so it must never be copied anywhere. `asked` counts
    the reads."""

    priority = 1  # type: ignore[assignment]
    SAID = "CredRead refused app-password-123"

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0

    def get_password(self, service: str, username: str) -> str | None:
        self.asked += 1
        raise Exception(1312, "CredRead", self.SAID)

    def set_password(self, service: str, username: str, password: str) -> None:
        raise Exception(1312, "CredWrite", self.SAID)

    def delete_password(self, service: str, username: str) -> None:
        raise Exception(1312, "CredDelete", self.SAID)


def _installed[T: keyring.backend.KeyringBackend](fake: T) -> Iterator[T]:
    previous = keyring.get_keyring()
    keyring.set_keyring(fake)
    try:
        yield fake
    finally:
        keyring.set_keyring(previous)


@pytest.fixture
def fake_keyring() -> Iterator[FakeKeyring]:
    yield from _installed(FakeKeyring())


@pytest.fixture
def fake_keyring_with_persist() -> Iterator[FakeKeyringWithPersist]:
    yield from _installed(FakeKeyringWithPersist())


@pytest.fixture
def failing_keyring() -> Iterator[FailingKeyring]:
    yield from _installed(FailingKeyring())


@pytest.fixture
def raising_keyring() -> Iterator[RaisingKeyring]:
    yield from _installed(RaisingKeyring())
