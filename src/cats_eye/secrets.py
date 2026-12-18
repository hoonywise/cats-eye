"""The password store: the operating system's, through keyring. A password never goes into a
log line or an error text.

Any failure of the store is `Unavailable`, whether keyring raises one of its own errors or the
store fails in its own words (Windows Credential Manager raises `pywintypes.error`). It names only
the kind of error: the store's own text is never copied, since it could echo a secret."""

from typing import Any

import keyring
import keyring.backend
import keyring.errors

SERVICE = "cats-eye"

_configured: keyring.backend.KeyringBackend | None = None


class Unavailable(Exception):
    """The password store cannot be used."""


def _store() -> keyring.backend.KeyringBackend:
    """The keyring, with its Windows `persist` setting applied once per backend: the password
    stays on this PC instead of roaming with the account."""
    global _configured
    try:
        current = keyring.get_keyring()
        if current is not _configured:
            if hasattr(current, "persist"):
                settable: Any = current  # `persist` is not on the base class
                settable.persist = "local machine"
            _configured = current
    except Exception as error:
        raise Unavailable(f"the password store cannot be opened: {type(error).__name__}") from None
    return current


def backend() -> str:
    """The name of the password store in use."""
    current = _store()
    return f"{type(current).__module__}.{type(current).__name__}"


def get(name: str) -> str | None:
    _store()
    try:
        return keyring.get_password(SERVICE, name)
    except Exception as error:
        raise Unavailable(f"the password store failed: {type(error).__name__}") from None


def put(name: str, value: str) -> None:
    _store()
    try:
        keyring.set_password(SERVICE, name, value)
    except Exception as error:
        raise Unavailable(f"the password store failed: {type(error).__name__}") from None


def forget(name: str) -> None:
    """Remove a password. No error when there is none. A store that refuses to delete is read
    back: only a password that is really gone counts as forgotten."""
    _store()
    try:
        keyring.delete_password(SERVICE, name)
    except keyring.errors.PasswordDeleteError:
        # Windows says this for a missing entry; a locked Mac Keychain, for one still there.
        if get(name) is not None:
            raise Unavailable("the password store did not remove it") from None
    except Exception as error:
        raise Unavailable(f"the password store failed: {type(error).__name__}") from None
