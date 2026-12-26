"""Exercise upgrades with synthetic data only. No host keys or provider calls."""

import asyncio
import base64
import json
import os
import stat
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from cloudops import agent_secrets, vault
from cloudops.providers.common import env
from cloudops.store import Store

from . import accounts, advisor, external, robot, safekeep, streaming, work
from .test_accounts import sample
from .test_links import profile


def legacy_model():
    identity = "0123456789abcdef"
    item = profile() | {"verified": 12345, "id": identity}
    return {"version": 17, "active": identity, "profiles": {identity: item}}


def bot():
    return {
        "client_id": "sample-robot-id",
        "client_secret": "sample-private-value",
        "robot_code": "example-code",
    }


def keyfile(role):
    return Path(os.environ["CLOUDOPS_KEY_DIR"]) / (role + ".key")


def assert_sealed(path, *private):
    blob = path.read_bytes()
    envelope = json.loads(blob)
    assert set(envelope) == {"format", "nonce", "ciphertext"}
    assert envelope["format"] == vault.FORMAT and len(base64.b64decode(envelope["nonce"])) == 12
    assert all(x.encode() not in blob for x in private)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    return blob


def test_preserve_legacy_models_robot_and_no_downgrade(tmp_path):
    model = tmp_path / "models.json"
    ding = tmp_path / "dingtalk.json"
    legacy = legacy_model()
    model.write_text(json.dumps(legacy), encoding="utf-8-sig")
    ding.write_text(json.dumps(bot()))
    store = external.Profiles(tmp_path)
    assert store.value == legacy and store.current()["verified"] == 12345
    private = profile()["key"]
    raw = assert_sealed(model, private, profile()["base"])
    assert_sealed(ding, *bot().values())
    assert private not in json.dumps(store.public())
    assert robot.Robot(store.vault).stream_pair() == (bot()["client_id"], bot()["client_secret"])
    assert external.Profiles(tmp_path).current() == store.current() and model.read_bytes() == raw
    store.commit(store.value["profiles"], store.value["active"])
    assert assert_sealed(model, private) != raw
    model.write_text(json.dumps(legacy))
    locked = external.Profiles(tmp_path)
    assert locked.error and not locked.current()
    with pytest.raises(vault.VaultError):
        store.vault.write("models.json", legacy)
    assert json.loads(model.read_text()) == legacy


def test_cloud_legacy_group_is_preflighted_and_retryable(tmp_path, monkeypatch):
    root = tmp_path / "identities"
    root.mkdir()
    a, b = root / "xiong1.json", root / "xiong2.json"
    a.write_text(json.dumps(sample()))
    b.write_text("{}")
    with pytest.raises(vault.VaultError):
        accounts.cloud_vault(root)
    assert json.loads(a.read_text()) == sample()
    second = sample() | {"ak": "dummy-second"}
    b.write_text(json.dumps(second))
    original = vault.os.replace

    def interrupt(temp, dest):
        if dest == b:
            raise OSError("fake failure")
        original(temp, dest)

    with monkeypatch.context() as patch:
        patch.setattr(vault.os, "replace", interrupt)
        with pytest.raises(vault.VaultError):
            accounts.cloud_vault(root)
    prior = assert_sealed(a, sample()["sk"])
    assert json.loads(b.read_text()) == second and not (root / vault.MARKER).exists()
    restored = accounts.cloud_vault(root)
    assert restored.read(a.name) == sample() and restored.read(b.name) == second
    assert a.read_bytes() == prior
    assert_sealed(b, second["ak"], second["sk"])
    assert len(list(root.iterdir())) == 3


@pytest.mark.parametrize(
    "fault",
    ["missing", "wrong", "truncated", "swap", "ciphertext", "marker", "version", "plaintext"],
)
def test_bad_key_or_modified_data_cannot_be_overwritten(tmp_path, fault):
    root = tmp_path / "identities"
    v = accounts.cloud_vault(root)
    v.write("xiong1.json", sample())
    v.write("xiong2.json", sample() | {"ak": "dummy-second"})
    path = root / "xiong1.json"
    key = keyfile("collector")
    if fault == "missing":
        key.unlink()
    if fault == "wrong":
        key.write_bytes(os.urandom(32))
    if fault == "truncated":
        key.write_bytes(b"short")
    if fault == "swap":
        path.write_bytes((root / "xiong2.json").read_bytes())
    if fault == "ciphertext":
        envelope = json.loads(path.read_text())
        blob = bytearray(base64.b64decode(envelope["ciphertext"]))
        blob[0] ^= 1
        envelope["ciphertext"] = base64.b64encode(blob).decode()
        path.write_text(json.dumps(envelope))
    if fault == "marker":
        (root / vault.MARKER).write_text("{}")
    if fault == "version":
        path.write_text(json.dumps(json.loads(path.read_text()) | {"format": "bad"}))
    if fault == "plaintext":
        path.write_text(json.dumps(sample()))
    before = path.read_bytes()
    with pytest.raises(vault.VaultError) as error:
        accounts.cloud_vault(root)
    assert sample()["sk"] not in str(error.value)
    with pytest.raises(vault.VaultError):
        v.write(path.name, sample())
    with pytest.raises(vault.VaultError):
        v.delete(path.name)
    assert path.read_bytes() == before
    if fault == "missing":
        assert not key.exists()


def test_explicit_external_key_requires_original_and_no_storage_in_data(tmp_path, monkeypatch):
    root = tmp_path / "identities"
    secret = tmp_path / "separate.key"
    monkeypatch.setenv("CLOUDOPS_KEY_FILE", str(secret))
    with pytest.raises(vault.VaultError):
        accounts.cloud_vault(root)
    assert not secret.exists()
    secret.write_bytes(os.urandom(32))
    v = accounts.cloud_vault(root)
    v.write("xiong1.json", sample())
    assert accounts.cloud_vault(root).read("xiong1.json") == sample()
    assert not keyfile("collector").exists()
    monkeypatch.setenv("CLOUDOPS_KEY_FILE", str(root / "bad.key"))
    (root / "bad.key").write_bytes(secret.read_bytes())
    with pytest.raises(vault.VaultError):
        accounts.cloud_vault(root)


@pytest.mark.parametrize("service", ["collector", "console"])
def test_offline_backup_compare_recovery_and_refusal(tmp_path, service):
    source = tmp_path / "original"
    restored = tmp_path / "restored"
    backup = tmp_path / "backup.vault"
    path = source / ("identities/xiong1.json" if service == "collector" else "private/models.json")
    path.parent.mkdir(parents=True)
    data = sample() if service == "collector" else legacy_model()
    old = json.dumps(data).encode()
    path.write_bytes(old)
    assert safekeep.run(service, "prepare", source, backup) == 1
    assert_sealed(backup, sample()["sk"], profile()["key"])
    assert path.read_bytes() == old
    with pytest.raises(vault.VaultError):
        safekeep.run(service, "prepare", source, backup)
    path.write_text(
        json.dumps(data | ({"region": "ap-beijing"} if service == "collector" else {"version": 20}))
    )
    with pytest.raises(vault.VaultError):
        safekeep.run(service, "compare", source, backup)
    path.write_bytes(old)
    assert safekeep.run(service, "compare", source, backup) == 1
    assert safekeep.run(service, "check", source, None) == 1
    assert safekeep.run(service, "recover", restored, backup) == 1
    assert safekeep.run(service, "compare", restored, backup) == 1
    with pytest.raises(vault.VaultError):
        safekeep.run(service, "recover", restored, backup)
    keyfile(service).unlink()
    with pytest.raises(vault.VaultError):
        safekeep.run(service, "recover", tmp_path / "empty", backup)
    assert not keyfile(service).exists()


def test_robot_api_only_returns_flags_and_no_sender(tmp_path, monkeypatch, caplog):
    app = FastAPI()
    app.state.cfg = {}
    app.state.store = Store(tmp_path / "work.db")
    work.setup(app.state.store)
    app.state.advisor = advisor.Advisor(tmp_path / "private")
    app.state.robot = robot.Robot(app.state.advisor.profiles.vault)
    app.state.console_stream = streaming.subscribe(app)
    streaming.attach(app)

    def deny(*args, **kwargs):
        raise AssertionError("A credential update must never subscribe")

    monkeypatch.setattr(streaming.ding, "DingTalkStreamClient", deny)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as c:
            api = "/console/stream/credentials/"
            assert (await c.post(api + "save", json=bot())).status_code == 403
            c.headers["X-CloudOps"] = "local"

            async def status():
                res = await c.get("/console/links")
                assert not any(v in res.text for v in bot().values())
                state = res.json()["ding"]
                assert state["mode"] == "local"
                return state["credentials"]

            initial = await status()
            fields = bot() | {"revision": initial["revision"]}
            assert not initial["configured"]
            for bad in ({"webhook": "bad"}, {"client_id": ""}, {"client_secret": "a\nb"}):
                res = await c.post(api + "save", json=fields | bad)
                assert res.status_code == 400 and bot()["client_secret"] not in res.text
            saved = await c.post(api + "save", json=fields)
            assert saved.json() == {"ok": True}
            latest = await status()
            assert latest["configured"] and latest["encrypted"]
            assert_sealed(tmp_path / "private" / robot.FILE, *bot().values())
            assert (await c.post(api + "save", json=fields)).status_code == 409
            app.state.cfg["console_stream"] = True
            removal = {"revision": latest["revision"], "confirmed": True}
            assert (await c.post(api + "remove", json=removal)).status_code == 409
            app.state.cfg["console_stream"] = False
            assert (
                await c.post(api + "remove", json=removal | {"confirmed": 1})
            ).status_code == 400
            assert (await c.post(api + "remove", json=removal)).is_success
            assert not (await status())["configured"]
            with app.state.store.tx() as db:
                events = [tuple(row) for row in db.execute("SELECT * FROM console_log")]
                assert len(events) == 2
            assert not any(v in (str(events) + caplog.text) for v in bot().values())

    asyncio.run(check())


def test_env_stream_migration_keeps_opt_in_and_removal(tmp_path, monkeypatch):
    for k, v in bot().items():
        monkeypatch.setenv("DING_" + k.upper(), v)
    v = external.console_vault(tmp_path)
    r = robot.Robot(v)
    assert not r.public()["configured"] and not (tmp_path / robot.FILE).exists()
    actual = r.stream_pair()
    assert actual == (bot()["client_id"], bot()["client_secret"])
    assert_sealed(tmp_path / robot.FILE, *bot().values())
    monkeypatch.setenv("DING_CLIENT_SECRET", "ignored")
    assert robot.Robot(external.console_vault(tmp_path)).stream_pair() == actual
    r.change("remove", {"revision": r.revision, "confirmed": True})
    with pytest.raises(ValueError):
        robot.Robot(external.console_vault(tmp_path)).stream_pair()


def test_worker_env_import_and_standalone_readers(tmp_path, monkeypatch):
    path = tmp_path / "private"
    monkeypatch.setenv("CLOUDOPS_AGENT_VAULT", str(path))
    original = {
        "TX1_AK": "dummy-worker-ak",
        "DING_CLIENT_SECRET": "dummy-app-value",
        "MODEL_TOKEN": "dummy-ai-value",
    }
    raw = "\n".join(k + "=" + v for k, v in original.items()).encode()
    assert agent_secrets.install(path, raw) == len(original)
    assert_sealed(path / "variables.json", *original.values())
    assert all(env(k) == v for k, v in original.items())
    with pytest.raises(ValueError):
        agent_secrets.install(path, raw)
    with pytest.raises(ValueError):
        agent_secrets.parse(b"FOO=first\nFOO=second")
    with pytest.raises(ValueError):
        agent_secrets.parse(b"FOO=${UNEXPANDED}")
    replacement = {"MODEL_TOKEN": "dummy-replaced"}
    agent_secrets.install(path, json.dumps(replacement).encode(), replace=True)
    assert env("MODEL_TOKEN") == replacement["MODEL_TOKEN"]
    monkeypatch.setenv("DING_CLIENT_SECRET", "stale-env")
    with pytest.raises(ValueError):
        env("DING_CLIENT_SECRET")
    accounts.cloud_vault(tmp_path / "accounts")
    external.console_vault(tmp_path / "models")
    assert len({keyfile(role).read_bytes() for role in ("agent", "collector", "console")}) == 3
