import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cloudops.agents.engine import sweep
from cloudops.integrations.ding import deliver
from cloudops.providers.loader import load
from cloudops.rsi.knowledge import improve


def test_loopback_recovery_and_learning(db, cfg, tmp_path):
    class Endpoint(BaseHTTPRequestHandler):
        body = b""

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(self.body)

    out = []

    def send(ids, msg):
        assert "example-admin" in ids
        out.append(msg)

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            cfg["accounts"] = {"qiniu": cfg["accounts"]["qiniu"]}
            account = cfg["accounts"]["qiniu"]
            spec = account["sources"]["script"]
            spec["url"] = f"http://127.0.0.1:{http.server_port}/app.js"
            account["sources"] = {"probe": spec}
            for seconds in (0, 300, 600):
                if seconds == 600:
                    Endpoint.body = b"console.log(1)"
                sweep(db, cfg, load, now=1700000000 + seconds)
                deliver(db, cfg, send)
                improve(db, cfg)
        finally:
            http.shutdown()
            thread.join()
    assert len(out) == 2 and "0 bytes" in out[0] and "resolved" in out[1]
    assert out[0].split()[0] == out[1].split()[0]
    assert len(list(tmp_path.rglob("SKILL.md"))) == 1
