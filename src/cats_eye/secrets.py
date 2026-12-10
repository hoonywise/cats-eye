"""The password store: the operating system's, through keyring. A password never goes into a
log line or an error text."""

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
    except keyring.errors.KeyringError as error:
        raise Unavailable(f"the password store cannot be opened: {type(error).__name__}") from None
    if current is not _configured:
        if hasattr(current, "persist"):
            settable: Any = current  # `persist` is not on the base class
            settable.persist = "local machine"
        _configured = current
    return current


def backend() -> str:
    """The name of the password store in use."""
    current = _store()
    return f"{type(current).__module__}.{type(current).__name__}"


def get(name: str) -> str | None:
    _store()
    try:
        return keyring.get_password(SERVICE, name)
    except keyring.errors.KeyringError as error:
        raise Unavailable(f"the password store failed: {type(error).__name__}") from None


def put(name: str, value: str) -> None:
    _store()
    try:
        keyring.set_password(SERVICE, name, value)
    except keyring.errors.KeyringError as error:
        raise Unavailable(f"the password store failed: {type(error).__name__}") from None


def forget(name: str) -> None:
    """Remove a password. No error when there is none."""
    _store()
    try:
        keyring.delete_password(SERVICE, name)
    except keyring.errors.PasswordDeleteError:
        pass
    except keyring.errors.KeyringError as error:
        raise Unavailable(f"the password store failed: {type(error).__name__}") from None
