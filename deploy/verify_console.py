"""Run only in the isolated console image, with temporary data and keys."""

import os
import secrets
from importlib.util import find_spec
from pathlib import Path

from fastapi.testclient import TestClient
from pc import identity
from pc.web import app

assert os.getuid() == 10001
assert find_spec("cloudops.alerts") is None
assert not Path("config.example.json").exists()
assert not list(Path("runtime").iterdir())
assert not list(Path("vault-keys").iterdir())
assert os.environ["CLOUDOPS_CONSOLE_HOST"] == "console.example.invalid"
origin = "https://console.example.invalid"
with TestClient(app, base_url=origin, headers={"Origin": origin, "X-CloudOps": "local"}) as c:
    assert c.get("/healthz").json() == {"status": "ok", "monitoring": False}
    assert app.state.console_stream is None
    assert not app.state.cfg["accounts"]["local-pc"]["sources"]
    assert c.get("/auth/session").json()["server"]
    assert c.get("/ui/login.js").is_success
    assert c.get("/ui/app.js").status_code == 401
    assert c.get("/console/accounts").status_code == 401
    ticket = identity.issue_local(app.state.store)
    payload = {"name": "admin", "code": ticket["code"], "password": secrets.token_urlsafe(28)}
    response = c.post("/auth/activate", json=payload)
    assert response.is_success
    assert all(
        k in response.headers["set-cookie"] for k in ("__Host-cloudops=", "Secure", "HttpOnly")
    )
    assert c.get("/ui/app.js").is_success
    c.headers["X-CloudOps-Session"] = c.get("/auth/session").json()["user"]["tag"]
    assert c.get("/auth/users").is_success
    assert c.get("/local-status").json()["server"]
    assert c.post("/console/drill/start", json={}).status_code == 403
    assert c.post("/auth/logout", json={}).is_success
    assert c.get("/ui/app.js").status_code == 401
print("Isolated console verified")
