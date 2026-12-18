import keyring
import pytest

from cats_eye import secrets
from tests.conftest import (
    FailingKeyring,
    FakeKeyring,
    FakeKeyringWithPersist,
    RaisingKeyring,
    StuckKeyring,
)


def test_put_get_forget(fake_keyring: FakeKeyring):
    secrets.put("mail", "app-password")
    assert fake_keyring.stored == {("cats-eye", "mail"): "app-password"}
    assert secrets.get("mail") == "app-password"
    secrets.forget("mail")
    secrets.forget("mail")
    assert secrets.get("mail") is None


def test_windows_password_stays_on_this_pc(fake_keyring_with_persist: FakeKeyringWithPersist):
    secrets.put("mail", "x")
    assert fake_keyring_with_persist.persist == "local machine"


def test_a_different_store_gets_the_setting_too(fake_keyring_with_persist: FakeKeyringWithPersist):
    secrets.put("a", "1")
    other = FakeKeyringWithPersist()
    keyring.set_keyring(other)  # the fixture puts the first one back afterwards
    secrets.put("a", "1")
    assert other.persist == "local machine"


def test_a_broken_password_store_is_one_plain_error(failing_keyring: FailingKeyring):
    with pytest.raises(secrets.Unavailable) as caught:
        secrets.get("mail")
    assert "broken" not in str(caught.value)
    with pytest.raises(secrets.Unavailable):
        secrets.put("mail", "x")
    with pytest.raises(secrets.Unavailable):
        secrets.forget("mail")


def test_a_store_that_fails_in_its_own_words_is_the_same_plain_error(
    raising_keyring: RaisingKeyring,
):
    for use in (
        lambda: secrets.get("mail"),
        lambda: secrets.put("mail", "x"),
        lambda: secrets.forget("mail"),
    ):
        with pytest.raises(secrets.Unavailable) as caught:
            use()
        assert str(caught.value) == "the password store failed: Exception"  # its kind, not text
        assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_a_store_that_cannot_be_opened_in_its_own_words_is_a_plain_error(
    monkeypatch: pytest.MonkeyPatch,
):
    def refused() -> None:
        raise OSError(1312, RaisingKeyring.SAID)

    monkeypatch.setattr(keyring, "get_keyring", refused)
    with pytest.raises(secrets.Unavailable) as caught:
        secrets.get("mail")
    assert str(caught.value) == "the password store cannot be opened: OSError"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_backend_names_the_store(fake_keyring: FakeKeyring):
    assert secrets.backend().endswith("FakeKeyring")


def test_a_delete_that_failed_is_not_reported_as_forgotten(stuck_keyring: StuckKeyring):
    secrets.put("mail", "app-password")
    with pytest.raises(secrets.Unavailable) as raised:
        secrets.forget("mail")
    assert "did not remove" in str(raised.value)
    assert "app-password" not in str(raised.value)
    assert stuck_keyring.stored == {("cats-eye", "mail"): "app-password"}


def test_a_delete_that_failed_and_cannot_be_read_back_is_unavailable(stuck_keyring: StuckKeyring):
    secrets.put("mail", "app-password")
    stuck_keyring.readable = False
    with pytest.raises(secrets.Unavailable) as raised:
        secrets.forget("mail")
    assert str(raised.value) == "the password store failed: OSError"


def test_a_missing_entry_still_counts_as_forgotten(fake_keyring: FakeKeyring):
    secrets.forget("never-kept")
    assert fake_keyring.stored == {}
