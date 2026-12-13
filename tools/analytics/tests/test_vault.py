import pytest

from analytics.vault import Vault, keygen


def test_vault(mongo_client, tmp_path, monkeypatch):
    path = tmp_path / "key"
    new = tmp_path / "new"
    keygen(path)
    keygen(new)
    monkeypatch.setenv("ANALYTICS_MASTER_KEY_FILE", str(path))
    with pytest.raises(FileExistsError):
        keygen(path)
    vault = Vault(mongo_client, path)
    vault.initialize()
    value = {"secret": "private-test-secret"}
    sealed = vault.seal(value)
    assert sealed.subtype == 6 and b"private-test-secret" not in sealed
    assert sealed != vault.seal(value)
    assert vault.open(sealed) == value
    with pytest.raises(ValueError):
        vault.open(value)
    vault.rotate(new)
    assert Vault(mongo_client, new).open(sealed) == value
