"""Boot the release image without any host mount, outside network, key or host port."""

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path


def legacy_collector():
    from pc.accounts import Fleet

    from cloudops.vault import FORMAT

    assert not Path("vault-keys/console.key").exists()
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        path = root / "identities/xiong1.json"
        path.parent.mkdir(mode=0o700)
        key = uuid.uuid4().hex
        data = dict(
            ak=uuid.uuid4().hex, sk=key, region="ap-guangzhou", scopes=["bill"], confirmed=True
        )
        path.write_text(json.dumps(data))
        for _ in range(2):
            without_network = Fleet(root, root / "prefs.json")
            assert without_network.accounts["xiong1"].keys == (data["ak"], key)
            assert json.loads(path.read_bytes())["format"] == FORMAT
            assert key not in path.read_text() and path.stat().st_mode & 0o777 == 0o600
    print("Offline cloud migration and encrypted restart passed.")


def inside():
    import httpx
    from pc import identity
    from pc.external import console_vault

    from cloudops.store import Store
    from cloudops.vault import FORMAT

    assert os.getuid() == 10001
    assert not Path("config.local.json").exists()
    assert not Path("runtime/identities").exists()
    assert not list(Path("pc").glob("test*.py"))
    assert not Path("pc/conftest.py").exists()
    assert not Path("vault-keys/collector.key").exists()
    assert all(not k.startswith(("DING_", "OPENAI_", "TCLOUD_")) for k in os.environ)
    base = "http://127.0.0.1:8080"
    with httpx.Client(base_url=base, timeout=8, trust_env=False) as client:
        for _ in range(80):
            try:
                response = client.get("/healthz")
                if response.status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("local worker never became healthy")
        assert response.json()["status"] == "ok" and response.json()["monitoring"]
        assert client.get("/console/accounts").status_code == 403
        assert client.post("/console/learning/verify").status_code == 403
        assert (
            client.post(
                "/console/models/save",
                headers={"X-CloudOps": "local", "Origin": "https://wrong.invalid"},
                json={},
            ).status_code
            == 403
        )
        client.headers.update({"X-CloudOps": "local", "Origin": base})
        assert "login.js" in client.get("/").text
        assert client.get("/console/accounts").status_code == 401
        assert client.get("/local-status").status_code == 401
        assert client.get("/auth/users").status_code == 401
        assert client.post("/console/models/save", json={}).status_code == 401
        assert not client.get("/auth/session").json()["initialized"]
        ticket = identity.issue_local(Store(Path("runtime/ops.db")))
        secret = uuid.uuid4().hex
        first = {"name": ticket["name"], "code": ticket["code"], "password": secret}
        response = client.post("/auth/activate", json=first).raise_for_status()
        assert "HttpOnly" in response.headers["set-cookie"]
        assert "samesite=strict" in response.headers["set-cookie"].lower()
        admin = client.get("/auth/session").json()["user"]
        assert admin["role"] == "admin" and "credentials" in admin["permissions"]
        client.headers["X-CloudOps-Session"] = admin["tag"]
        assert "entry.js" in client.get("/").text
        assert client.get("/auth/users").json()["users"][0]["name"] == "admin"
        for role in ("viewer", "ops", "finance"):
            with httpx.Client(
                base_url=base, headers={"X-CloudOps": "local", "Origin": base}, trust_env=False
            ) as other:
                new = (
                    client.post(
                        "/auth/users/create",
                        json={
                            "name": role,
                            "role": role,
                            "accounts": ["xiong2"],
                            "modules": ["accounts", "health", "review", "links"]
                            + (["cost"] if role == "finance" else []),
                        },
                    )
                    .raise_for_status()
                    .json()
                )
                other.post(
                    "/auth/activate",
                    json={"name": role, "password": uuid.uuid4().hex, "code": new["code"]},
                ).raise_for_status()
                person = other.get("/auth/session").json()["user"]
                assert person["role"] == role
                other.headers.update({"X-CloudOps-Session": person["tag"], "X-Role": "admin"})
                assert other.get("/auth/users").status_code == 403
                assert other.get("/console/knowledge").status_code == 403
                assert other.get("/console/resources/life").status_code == 403
                health = other.get("/console/resources/health").raise_for_status().json()
                assert set(health["accounts"]) == {"xiong2"}
                assert "budgets" not in health and "history" not in health["accounts"]["xiong2"]
                assert other.post("/console/accounts/xiong1/sync", json={}).status_code == 403
                assert other.get("/console/costs").status_code == (
                    200 if role == "finance" else 403
                )
                rows = other.get("/console/accounts").raise_for_status().json()
                assert [r["id"] for r in rows["accounts"]] == ["xiong2"]
                if role == "finance":
                    record = other.get("/console/costs").json()
                    assert set(record["accounts"]) == {"xiong2"}
                    assert "company" not in str(record["budgets"])
                    scoped = {
                        "month": "default",
                        "rev": record["budgets"]["rev"],
                        "limits": {"xiong2": 2500},
                    }
                    budget_path = "/console/costs/budget"
                    assert (
                        other.post(
                            budget_path, json={**scoped, "limits": {"company": 2500}}
                        ).status_code
                        == 403
                    )
                    updated = other.post(budget_path, json=scoped).raise_for_status().json()
                    assert updated["plans"]["default"]["limits"] == scoped["limits"]
                    assert "company" not in str(updated)
                else:
                    assert "archive" not in rows
                assert other.get("/console/work").status_code == 200
                links = other.get("/console/links").json()
                assert (
                    "profiles" not in links["ai"] and "revision" not in links["ding"]["credentials"]
                )
                for path in (
                    "accounts/xiong1/connect",
                    "accounts/volc/save",
                    "accounts/qiniu/forget",
                    "models/save",
                    "models/test",
                    "models/delete",
                    "models/activate",
                    "stream/credentials/save",
                    "stream/credentials/remove",
                ):
                    assert other.post("/console/" + path, json={"role": "admin"}).status_code == 403
                member = next(
                    x for x in client.get("/auth/users").json()["users"] if x["name"] == role
                )
                client.post(
                    "/auth/users/scope",
                    json={
                        "name": role,
                        "role": role,
                        "revision": member["revision"],
                        "accounts": [],
                        "modules": [],
                    },
                ).raise_for_status()
                assert other.get("/console/work").status_code == 401
        print("PC activation, authentication and administrator-only credential access passed.")
        for js in [
            "app",
            "login",
            "entry",
            "session",
            "members",
            "scoped",
            "accounts",
            "operations",
            "links",
            "models",
            "learning",
            "cost",
            "tx",
            "risk",
        ]:
            assert client.get("/ui/" + js + ".js").status_code == 200
        for _ in range(20):
            sample = client.get("/console/accounts")
            if sample.status_code == 200:
                break
            time.sleep(1)
        rows = sample.raise_for_status().json()["accounts"]
        assert len(rows) == 4 and all(r["source"] == "none" and not r["results"] for r in rows)
        for row in rows:
            assert row["revision"] and not set(row).intersection({"ak", "sk", "keys"})
            path = "/console/accounts/" + row["id"] + "/connect"
            incomplete = {"revision": row["revision"], "confirmed": False}
            assert client.post(path, json=incomplete).status_code == 400
            assert (
                client.post(
                    path, headers={"Origin": "https://wrong.invalid"}, json=incomplete
                ).status_code
                == 403
            )
        data = client.get("/console/costs").raise_for_status().json()
        assert len(data["months"]) == 7 and not any(r["enabled"] for r in data["accounts"].values())
        links = client.get("/console/links").raise_for_status().json()
        assert (
            links["ding"]["mode"] == "local"
            and not links["ding"]["credentials"]["configured"]
            and not links["ding"]["credentials"]["storage_error"]
            and links["ai"]["encrypted"]
            and not links["ai"]["active"]
            and not links["ai"]["profiles"]
        )
        assert client.post("/console/advice", json={"scope": "all"}).status_code == 409
        assert client.post("/console/advice/preview", json={}).status_code == 409
        protocols = client.post("/console/lab/protocols", json={}).raise_for_status().json()
        assert protocols["offline"] and protocols["passed"] == protocols["total"] == 36
        matrix = client.post("/console/stream/matrix", json={}).raise_for_status().json()
        assert matrix["passed"] == matrix["total"] == 64 and not matrix["sent"]
        assert not client.get("/console/knowledge").raise_for_status().json()["drafts"]
        assert "as_of" in client.get("/console/costs/progress").raise_for_status().json()
        record = {
            "id": "",
            "base": "https://gateway.example.com/v1",
            "label": "Example",
            "protocol": "chat",
            "timeout": 10,
            "tokens": 400,
            "model": "fixture",
            "key": uuid.uuid4().hex,
        }
        saved = (
            client.post("/console/models/save", json={"profile": record, "version": 0})
            .raise_for_status()
            .json()
        )
        robot = {k: uuid.uuid4().hex for k in ("client_id", "client_secret", "robot_code")}
        endpoint = "/console/stream/credentials/"
        change = {**robot, "revision": links["ding"]["credentials"]["revision"]}
        assert (
            client.post(
                endpoint + "save", headers={"Origin": "https://wrong.invalid"}, json=change
            ).status_code
            == 403
        )
        assert client.post(endpoint + "save", json=change).json() == {"ok": True}
        latest = client.get("/console/links").raise_for_status()
        assert all(value not in latest.text for value in [*robot.values(), record["key"]])
        ding = latest.json()["ding"]
        assert ding["credentials"]["encrypted"] and ding["mode"] == "local"
        root = Path("runtime/private")
        files = console_vault(root)
        for name in ("models.json", "dingtalk.json"):
            path = root / name
            assert path.stat().st_mode & 0o777 == 0o600
            assert json.loads(path.read_bytes())["format"] == FORMAT
            assert all(value not in path.read_text() for value in [*robot.values(), record["key"]])
        assert files.read("dingtalk.json") == robot
        assert files.read("models.json")["profiles"][saved["id"]]["key"] == record["key"]
        assert client.post(
            endpoint + "remove",
            json={"revision": ding["credentials"]["revision"], "confirmed": True},
        ).is_success
        assert files.read("dingtalk.json") == {"removed": True}
        assert (
            client.post(
                "/console/models/activate", json={"id": saved["id"], "version": 1}
            ).status_code
            == 409
        )
        assert client.post(
            "/console/models/delete", json={"id": saved["id"], "version": 1}
        ).is_success
        for role in ("admin", "ops", "viewer", "finance"):
            check = (
                client.post("/console/stream/replay", json={"role": role, "scenario": "重复回调"})
                .raise_for_status()
                .json()
            )
            assert check["acks"] == 2 and check["sent"] is False
            assert check["local_changes"] == int(role in ("ops", "admin"))
        test = client.post("/console/learning/verify").raise_for_status().json()
        assert test["passed"] and len(test["details"]) == 10
        packet = client.get("/console/learning/packet").raise_for_status().json()
        assert "checks" in packet and sum(packet["checks"].values()) >= 40
        assert not client.get("/console/work").raise_for_status().json()["cases"]
        client.post("/auth/logout").raise_for_status()
        assert client.get("/console/accounts").status_code == 401
        client.post("/auth/login", json={"name": "admin", "password": secret}).raise_for_status()
        assert (
            client.get("/console/accounts").status_code == 401
        )  # An old tab cannot use a new cookie.
        client.headers["X-CloudOps-Session"] = client.get("/auth/session").json()["user"]["tag"]
        assert client.get("/console/accounts").status_code == 200
        print("Isolated PC console, collector, external settings, Stream and RSI passed.")


def smoke(image):
    if not image.startswith("keepwork-cloudops-agent:"):
        raise ValueError("unexpected tag")
    name = "cloudops-check-" + uuid.uuid4().hex[:10]

    def docker(*args, **kw):
        return subprocess.run(["docker", *args], check=True, **kw)

    common = [
        "run",
        "-d",
        "--network",
        name,
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--tmpfs",
        "/tmp:rw,mode=1777",
        "--tmpfs",
        "/app/runtime:rw,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        "/app/vault-keys:rw,uid=10001,gid=10001,mode=0700",
    ]
    containers = []
    docker("network", "create", "--internal", name, stdout=subprocess.DEVNULL)
    bridge = name + "-bridge"
    docker("volume", "create", bridge, stdout=subprocess.DEVNULL)
    try:
        for kind, module in [("collector", "accounts"), ("console", "web")]:
            listener = (
                ["--uds", "/app/bridge/collector.sock"]
                if kind == "collector"
                else ["--host", "0.0.0.0", "--port", "8080"]
            )
            args = [
                *common,
                "--network-alias",
                kind,
                "--name",
                name + "-" + kind,
                "--env",
                "CLOUDOPS_CONFIG=/app/pc.example.json",
                "--volume",
                bridge + ":/app/bridge" + (":ro" if kind == "console" else ""),
                image,
                "python",
                "-m",
                "uvicorn",
                "pc." + module + ":app",
                *listener,
                "--no-access-log",
            ]
            result = docker(*args, stdout=subprocess.PIPE)
            containers.append(result.stdout.strip().decode("ascii"))
        data = json.loads(docker("inspect", *containers, stdout=subprocess.PIPE).stdout)
        assert all(
            not row["HostConfig"]["PortBindings"]
            and not any(m["Type"] == "bind" for m in row["Mounts"])
            for row in data
        )
        docker(
            "exec",
            "-i",
            containers[-1],
            "python",
            "-",
            "--inside",
            input=Path(__file__).read_bytes(),
            timeout=130,
        )
        docker(
            "exec",
            "-i",
            containers[0],
            "python",
            "-",
            "--legacy",
            input=Path(__file__).read_bytes(),
            timeout=30,
        )
    except Exception:
        for identity in containers:
            subprocess.run(["docker", "logs", "--tail", "18", identity], check=False)
        raise
    finally:
        for identity in containers:
            subprocess.run(
                ["docker", "container", "rm", "--force", identity],
                check=False,
                stdout=subprocess.DEVNULL,
            )
        docker("volume", "rm", bridge, stdout=subprocess.DEVNULL)
        docker("network", "rm", name, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run smoke tests with Python assertions enabled")
    if sys.argv[1] == "--inside":
        inside()
    elif sys.argv[1] == "--legacy":
        legacy_collector()
    else:
        smoke(sys.argv[1])
