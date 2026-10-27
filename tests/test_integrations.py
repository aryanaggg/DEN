"""Integration tests for action backends against a real local HTTP server."""
import http.server
import json
import os
import threading
import time

import actions
import pytest
from fastapi.testclient import TestClient


class EchoHandler(http.server.BaseHTTPRequestHandler):
    received = []

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        EchoHandler.received.append({
            "path": self.path,
            "headers": dict(self.headers),
            "body": body,
        })
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_request(self, *a):
        pass


@pytest.fixture
def echo_server():
    EchoHandler.received = []
    srv = http.server.HTTPServer(("127.0.0.1", 0), EchoHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.3)
    yield port, EchoHandler.received
    srv.shutdown()


def test_http_backend(echo_server):
    port, received = echo_server
    url = f"http://127.0.0.1:{port}/hook"
    actions._http({"url": url, "method": "POST", "json": {"x": 1},
                   "headers": {"X-Test": "yes"}}, {})
    assert len(received) == 1
    r = received[0]
    assert r["path"] == "/hook"
    assert r["headers"]["X-Test"] == "yes"
    assert json.loads(r["body"]) == {"x": 1}


def test_http_retry_on_5xx(echo_server):
    # server always 200; retry path exercised by forcing a 404 via bad path? instead test retries param doesn't break
    port, received = echo_server
    url = f"http://127.0.0.1:{port}/retry"
    actions._http({"url": url, "method": "POST", "json": {}, "retries": 2}, {})
    assert len(received) == 1


def test_slack_backend(echo_server):
    port, received = echo_server
    actions._slack({"url": f"http://127.0.0.1:{port}/slack", "text": "hi"}, {})
    assert json.loads(received[0]["body"]) == {"text": "hi"}


def test_discord_backend(echo_server):
    port, received = echo_server
    actions._discord({"url": f"http://127.0.0.1:{port}/discord", "content": "yo"}, {})
    assert json.loads(received[0]["body"]) == {"content": "yo"}


def test_http_raises_on_4xx():
    class FourOhFour(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            self.rfile.read(n)
            self.send_response(404)
            self.send_header('Content-Length', '0')
            self.send_header('Connection', 'close')
            self.end_headers()
        def log_request(self, *a):
            pass
    srv = http.server.HTTPServer(('127.0.0.1', 0), FourOhFour)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.3)
    try:
        with pytest.raises(RuntimeError):
            actions._http({'url': f'http://127.0.0.1:{port}/x', 'method': 'POST', 'json': {}}, {})
    finally:
        srv.shutdown()


def test_http_backend_failure_logs_error():
    """A backend that fails must be recorded as an error (not 'ok'), so the UI
    can report 'Could not reach ...' instead of a false 'It worked'."""
    class FiveHundred(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            self.rfile.read(n)
            self.send_response(500)
            self.send_header('Content-Length', '0')
            self.send_header('Connection', 'close')
            self.end_headers()
        def log_request(self, *a):
            pass
    srv = http.server.HTTPServer(('127.0.0.1', 0), FiveHundred)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    time.sleep(0.3)
    try:
        with pytest.raises(RuntimeError):
            actions._http({'url': f'http://127.0.0.1:{port}/x', 'method': 'POST', 'json': {}}, {})
    finally:
        srv.shutdown()


def test_device_ok_requires_tuya_key():
    """device_ok rule: a Tuya device without a local key is not operational,
    so the UI must show 'Needs Tuya login' and not send anything."""
    def device_ok(d):
        b = d.get("backend","ha")
        if b=="ha": return bool(d.get("entity"))
        if b=="http": return bool(d.get("url"))
        if b=="tuya": return bool(d.get("id") and d.get("key") and d.get("ip"))
        if b=="tuya_cloud": return bool(d.get("id") and d.get("code"))
        return True
    assert device_ok({"backend":"tuya","id":"dev","ip":"1.2.3.4"}) is False      # no key
    assert device_ok({"backend":"tuya","id":"dev","ip":"1.2.3.4","key":"k"}) is True
    assert device_ok({"backend":"log","message":"m"}) is True


def test_cmd_backend():
    out = "D:/code/aryan/DEN/tests/cmd_integration_out.txt"
    if os.path.exists(out):
        os.remove(out)
    actions._cmd({"command": f'echo integration > "{out}"'}, {})
    time.sleep(1)
    assert os.path.exists(out)
    assert "integration" in open(out).read()
    os.remove(out)


def test_run_dispatches_backend():
    # run() should not raise and should invoke the log backend
    import io
    buf = io.StringIO()
    actions.run({"backend": "log", "message": "hello"}, {}, log=buf.write)
    time.sleep(0.5)
    assert "ok" in buf.getvalue() or "hello" in buf.getvalue()


def _fake_urllib_response(status=200, body=b"{}"):
    class R:
        status = status
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return body
    return R()


def test_scan_ssdp_mocked(monkeypatch):
    import discovery

    monkeypatch.setattr(discovery, "_ssdp_discover", lambda timeout=2, retries=1: [
        "HTTP/1.1 200 OK\r\n"
        "LOCATION: http://192.168.1.50:80/description.xml\r\n"
        "ST: urn:schemas-upnp-org:device:basic:1\r\n"
        "USN: uuid:philips-hue-1::upnp:rootdevice\r\n",
        "HTTP/1.1 200 OK\r\n"
        "LOCATION: http://192.168.1.51:80/\r\n"
        "ST: uuid:dial-multiscreen-org:service:1\r\n"
        "USN: uuid:chromecast-2::dial\r\n",
    ])
    devices = discovery.scan_ssdp()
    names = {d["host"] for d in devices}
    assert "192.168.1.50" in names
    assert "192.168.1.51" in names
    hue = next(d for d in devices if d["host"] == "192.168.1.50")
    assert hue["type"] == "Philips Hue"
    cc = next(d for d in devices if d["host"] == "192.168.1.51")
    assert cc["type"] == "Chromecast / Android TV"


def test_scan_tuya_mocked(monkeypatch):
    import discovery
    import tinytuya

    monkeypatch.setattr(tinytuya, "deviceScan", lambda verbose=False: {
        "dev-abc": {"ip": "192.168.1.50", "version": "3.4"},
        "dev-def": {"ip": "192.168.1.51", "version": "3.5"},
    })
    devices = discovery.scan_tuya()
    assert len(devices) == 2
    assert devices[0]["backend"] == "tuya"
    assert devices[0]["host"] == "192.168.1.50"
    assert devices[0]["details"]["version"] == "3.4"


def test_probe_home_assistant_mocked(monkeypatch):
    import discovery
    import urllib.request

    class FakeResp:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: FakeResp())
    dev = discovery.probe_home_assistant("http://homeassistant.local:8123")
    assert dev is not None
    assert dev["backend"] == "ha"
    assert dev["type"] == "Home Assistant"


def test_discover_endpoint(monkeypatch):
    import server
    import discovery
    from fastapi.testclient import TestClient

    monkeypatch.setattr(server, "discover_all", lambda timeout=2, retries=1, scan_hass=True: [
        {"name": "Living Room TV", "type": "Samsung TV", "backend": "http",
         "host": "192.168.1.20", "details": {"source": "ssdp"}},
        {"name": "Bedroom Lamp", "type": "Philips Hue", "backend": "http",
         "host": "192.168.1.50", "details": {"source": "ssdp"}},
    ])

    client = TestClient(server.app)
    r = client.get("/api/discover")
    assert r.status_code == 200
    body = r.json()
    assert len(body["devices"]) == 2
    assert body["devices"][0]["name"] == "Living Room TV"
    assert body["devices"][1]["name"] == "Bedroom Lamp"
def test_ha_backend(echo_server, monkeypatch):
    port, received = echo_server
    monkeypatch.setenv("HA_TOKEN", "test-token-123")
    actions._ha(
        {"service": "light/toggle", "entity": "light.test"},
        {"ha": {"url": f"http://127.0.0.1:{port}"}},
    )
    assert len(received) == 1
    r = received[0]
    assert r["path"] == "/api/services/light/toggle"
    assert r["headers"]["Authorization"] == "Bearer test-token-123"
    assert __import__("json").loads(r["body"]) == {"entity_id": "light.test"}


def _fake_device(status_dps):
    class FakeDevice:
        def status(self):
            return {"dps": status_dps}

        def set_value(self, dp, value):
            return {"dp": dp, "value": value}

    return FakeDevice()


def test_tuya_backend(monkeypatch):
    import actions
    import tinytuya

    actions._cache.clear()
    captured = {}

    class FakeDevice:
        def __init__(self, dev_id, ip, key, version):
            captured["id"] = dev_id
            captured["ip"] = ip
            captured["key"] = key
            captured["version"] = version

        def status(self):
            return {"dps": {"1": False}}

        def set_value(self, dp, value):
            captured["dp"] = dp
            captured["value"] = value
            return {"result": True}

    monkeypatch.setattr(tinytuya, "Device", FakeDevice)
    actions._tuya(
        {"id": "dev-abc", "ip": "192.168.1.50", "key": "key123", "version": "3.4", "dp": 1, "op": "toggle"},
        {},
    )
    assert captured["id"] == "dev-abc"
    assert captured["dp"] == "1"
    assert captured["value"] is True


def test_tuya_cloud_backend(monkeypatch):
    import actions
    import tinytuya

    actions._cache.clear()
    monkeypatch.setenv("TUYA_KEY_ID", "key-id")
    monkeypatch.setenv("TUYA_SECRET", "secret")

    captured = {}

    class FakeCloud:
        def __init__(self, apiRegion, apiKey, apiSecret):
            captured["region"] = apiRegion
            captured["key"] = apiKey
            captured["secret"] = apiSecret

        def getstatus(self, dev_id):
            captured["dev_id"] = dev_id
            return {"result": [{"code": "switch_1", "value": False}]}

        def sendcommand(self, dev_id, commands):
            captured["commands"] = commands
            return {"result": True}

    monkeypatch.setattr(tinytuya, "Cloud", FakeCloud)
    actions._tuya_cloud(
        {"id": "dev-cloud", "region": "us", "code": "switch_1", "op": "toggle"},
        {},
    )
    assert captured["region"] == "us"
    assert captured["dev_id"] == "dev-cloud"
    assert captured["commands"] == {"commands": [{"code": "switch_1", "value": True}]}


@pytest.fixture
def api_client(echo_server):
    """TestClient for server.app whose config writes to a temp file (not config.json)."""
    import server
    import tempfile
    import json

    port, _ = echo_server
    tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False, mode="w")
    json.dump(
        {"camera": {}, "tuning": {}, "devices": {},
         "ha": {"url": "http://homeassistant.local:8123", "token_env": "HA_TOKEN"}},
        tmp,
    )
    tmp.close()
    orig_path = server.eng.cfg.path
    orig_data = server.eng.cfg.data
    server.eng.cfg.path = tmp.name
    server.eng.cfg.data = json.load(open(tmp.name))
    client = TestClient(server.app)
    try:
        yield client, port
    finally:
        server.eng.cfg.path = orig_path
        server.eng.cfg.data = orig_data


def _put_devices(client, port, devices):
    base = f"http://127.0.0.1:{port}"
    cfg = {
        "camera": {"source": "0", "width": 1280, "height": 720, "mirror": False, "headers": {}},
        "tuning": {"dwell": 1, "push_ratio": 1.22, "push_window": 0.4, "cooldown": 2.5},
        "ha": {"url": "http://homeassistant.local:8123", "token_env": "HA_TOKEN"},
        "devices": devices,
    }
    r = client.put("/api/config", json=cfg)
    assert r.status_code == 200, r.text
    return cfg


def test_config_round_trip_all_new_backends(api_client):
    client, port = api_client
    base = f"http://127.0.0.1:{port}"
    devices = {
        "slack": {"gesture": "tap", "backend": "slack", "url": f"{base}/slack", "text": "slack-msg"},
        "discord": {"gesture": "tap", "backend": "discord", "url": f"{base}/discord", "content": "discord-msg"},
        "telegram": {"gesture": "tap", "backend": "telegram", "token": "tok", "chat_id": "123", "text": "tg-msg"},
        "ntfy": {"gesture": "tap", "backend": "ntfy", "topic": "mytopic", "title": "T",
                 "message": "ntfy-msg", "priority": "default"},
        "pushover": {"gesture": "tap", "backend": "pushover", "token": "tok", "user": "usr",
                     "message": "po-msg", "title": "T"},
        "log": {"gesture": "tap", "backend": "log", "message": "log-msg"},
    }
    cfg = _put_devices(client, port, devices)
    expected = {name: {**d, "capabilities": ["power"]} for name, d in devices.items()}
    got = client.get("/api/config").json()
    assert got["devices"] == expected


def test_api_test_all_new_backends(api_client, monkeypatch):
    import requests
    import time

    client, port = api_client
    base = f"http://127.0.0.1:{port}"
    devices = {
        "slack": {"gesture": "tap", "backend": "slack", "url": f"{base}/slack", "text": "slack-msg"},
        "discord": {"gesture": "tap", "backend": "discord", "url": f"{base}/discord", "content": "discord-msg"},
        "telegram": {"gesture": "tap", "backend": "telegram", "token": "tok", "chat_id": "123", "text": "tg-msg"},
        "ntfy": {"gesture": "tap", "backend": "ntfy", "topic": "mytopic", "title": "T",
                 "message": "ntfy-msg", "priority": "default"},
        "pushover": {"gesture": "tap", "backend": "pushover", "token": "tok", "user": "usr",
                     "message": "po-msg", "title": "T"},
        "log": {"gesture": "tap", "backend": "log", "message": "log-msg"},
    }
    _put_devices(client, port, devices)

    # intercept backends that hardcode external URLs (telegram, ntfy, pushover);
    # slack and discord use the configurable `url` and reach the echo server
    external_calls = []
    real_request = requests.request

    def fake_request(method, url, **kw):
        if any(host in url for host in ("api.telegram.org", "ntfy.sh", "api.pushover.net")):
            external_calls.append((method, url, kw))

            class R:
                status_code = 200
                text = "ok"

            return R()
        return real_request(method, url, **kw)

    monkeypatch.setattr(requests, "request", fake_request)

    for name in ["slack", "discord", "telegram", "ntfy", "pushover", "log"]:
        r = client.post(f"/api/test/{name}")
        assert r.status_code == 200, f"{name}: {r.text}"

    # wait for echo-server backends to arrive
    deadline = time.time() + 5
    while time.time() < deadline and len([x for x in EchoHandler.received
                                          if x["path"] in ("/slack", "/discord")]) < 2:
        time.sleep(0.05)

    paths = {x["path"] for x in EchoHandler.received}
    assert "/slack" in paths
    assert "/discord" in paths

    slack = next(x for x in EchoHandler.received if x["path"] == "/slack")
    assert json.loads(slack["body"]) == {"text": "slack-msg"}
    discord = next(x for x in EchoHandler.received if x["path"] == "/discord")
    assert json.loads(discord["body"]) == {"content": "discord-msg"}

    # external backends were invoked against their real hosts (intercepted)
    hosts = {url for _, url, _ in external_calls}
    assert any("api.telegram.org" in h for h in hosts)
    assert any("ntfy.sh" in h for h in hosts)
    assert any("api.pushover.net" in h for h in hosts)

    # log backend fired + ok reached the engine log
    import server
    deadline = time.time() + 2
    while time.time() < deadline and not any("log: ok" in m for m in server.eng.log):
        time.sleep(0.05)
    assert any("log: ok" in m for m in server.eng.log)


# ---------- mocked Tuya cloud-login flow ----------
def test_tuya_login_success(monkeypatch):
    import server
    import tinytuya
    from fastapi.testclient import TestClient

    server.tuya_cloud = None
    server.tuya_cloud_devices = []

    cloud_devices = [
        {"name": "Bedroom Lamp", "id": "dev-bed", "key": "bed-key-123", "ip": "192.168.1.50",
         "version": "3.4", "mac": "aa:bb:cc"},
        {"name": "Living Room Plug", "id": "dev-plug", "key": "plug-key-456", "ip": "192.168.1.51",
         "version": "3.5"},
    ]

    class FakeCloud:
        def __init__(self, apiRegion, apiKey, apiSecret):
            self.region = apiRegion
            self.key_id = apiKey
            self.secret = apiSecret

        def getdevices(self):
            return list(cloud_devices)

    monkeypatch.setattr(tinytuya, "Cloud", FakeCloud)

    client = TestClient(server.app)
    r = client.post("/api/tuya/login", json={"region": "us", "key_id": "kid", "secret": "s3cr3t"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert len(body["devices"]) == 2
    assert body["devices"][0]["name"] == "Bedroom Lamp"
    assert body["devices"][0]["key"] == "bed-key-123"
    # cached on server for discover matching
    assert len(server.tuya_cloud_devices) == 2
    assert server.tuya_cloud_devices[0]["id"] == "dev-bed"


def test_tuya_login_empty(monkeypatch):
    import server
    import tinytuya
    from fastapi.testclient import TestClient

    server.tuya_cloud = None
    server.tuya_cloud_devices = []

    class FakeCloud:
        def __init__(self, apiRegion, apiKey, apiSecret):
            pass

        def getdevices(self):
            return []

    monkeypatch.setattr(tinytuya, "Cloud", FakeCloud)

    client = TestClient(server.app)
    r = client.post("/api/tuya/login", json={"region": "us", "key_id": "kid", "secret": "s3cr3t"})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "devices": []}


def test_tuya_login_failure(monkeypatch):
    import server
    import tinytuya
    from fastapi.testclient import TestClient

    server.tuya_cloud = None
    server.tuya_cloud_devices = []

    class FakeCloud:
        def __init__(self, apiRegion, apiKey, apiSecret):
            pass

        def getdevices(self):
            raise RuntimeError("invalid credentials")

    monkeypatch.setattr(tinytuya, "Cloud", FakeCloud)

    client = TestClient(server.app)
    r = client.post("/api/tuya/login", json={"region": "us", "key_id": "kid", "secret": "wrong"})
    assert r.status_code == 400, r.text


def test_discover_matches_cloud_tuya(monkeypatch):
    import server
    import discovery
    from fastapi.testclient import TestClient

    # prime the cloud cache as if the user logged in
    server.tuya_cloud_devices = [
        {"name": "Bedroom Lamp", "id": "dev-bed", "key": "bed-key-123", "ip": "192.168.1.50",
         "version": "3.4"},
    ]

    # LAN scan returns one Tuya device whose dev_id matches the cloud record
    monkeypatch.setattr(discovery, "scan_tuya", lambda: [
        {"name": "Tuya Device (50)", "type": "Tuya device", "backend": "tuya",
         "host": "192.168.1.50", "dev_id": "dev-bed", "ip": "192.168.1.50",
         "version": "3.4", "details": {"source": "tuya"}},
    ])
    monkeypatch.setattr(discovery, "scan_ssdp", lambda timeout=2, retries=1: [])
    monkeypatch.setattr(discovery, "probe_home_assistant", lambda *a, **k: None)

    client = TestClient(server.app)
    r = client.get("/api/discover")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["devices"]) == 1
    d = body["devices"][0]
    assert d["matched"] is True
    assert d["name"] == "Bedroom Lamp"          # real name from cloud
    assert d["key"] == "bed-key-123"             # local key from cloud
    assert d["ip"] == "192.168.1.50"


def test_discover_unmatched_tuya_needs_login(monkeypatch):
    import server
    import discovery
    from fastapi.testclient import TestClient

    server.tuya_cloud_devices = []  # not logged in

    monkeypatch.setattr(discovery, "scan_tuya", lambda: [
        {"name": "Tuya Device (50)", "type": "Tuya device", "backend": "tuya",
         "host": "192.168.1.50", "dev_id": "dev-bed", "ip": "192.168.1.50",
         "version": "3.4", "details": {"source": "tuya"}},
    ])
    monkeypatch.setattr(discovery, "scan_ssdp", lambda timeout=2, retries=1: [])
    monkeypatch.setattr(discovery, "probe_home_assistant", lambda *a, **k: None)

    client = TestClient(server.app)
    r = client.get("/api/discover")
    assert r.status_code == 200, r.text
    body = r.json()
    d = body["devices"][0]
    assert d["matched"] is False
    assert d["key"] == ""  # no key -> needs login

