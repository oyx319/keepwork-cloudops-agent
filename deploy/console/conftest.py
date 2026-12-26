"""All console tests use an isolated key mount, even if the caller runs a real instance."""

import pytest


@pytest.fixture(autouse=True)
def separate_vault_keys(tmp_path_factory, monkeypatch):
    monkeypatch.delenv("CLOUDOPS_KEY_FILE", raising=False)
    monkeypatch.setenv("CLOUDOPS_KEY_DIR", str(tmp_path_factory.mktemp("test-keys")))
    for name in ("DING_CLIENT_ID", "DING_CLIENT_SECRET", "DING_ROBOT_CODE"):
        monkeypatch.delenv(name, raising=False)
