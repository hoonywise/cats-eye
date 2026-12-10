import keyring
import pytest

from cats_eye import secrets
from tests.conftest import FailingKeyring, FakeKeyring, FakeKeyringWithPersist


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


def test_backend_names_the_store(fake_keyring: FakeKeyring):
    assert secrets.backend().endswith("FakeKeyring")
