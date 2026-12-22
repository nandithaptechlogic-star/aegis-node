import io
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import zipfile

ROOT_DIR = Path(__file__).resolve().parent.parent


def _login(client, username, password):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_zip_bundle_auth_and_contents_and_secret_safety(client):
    # 1. Unauthenticated rejected
    assert client.get("/api/v1/agent/bundle.zip").status_code == 401

    # 2. Viewer (non-admin) rejected
    admin_tok = _login(client, "admin", "AdminStrongPass123!")
    ah = {"Authorization": f"Bearer {admin_tok}"}
    client.post("/api/v1/users", json={"username": "bundle_viewer", "password": "ViewerPass123!", "role": "viewer"}, headers=ah)
    v_tok = _login(client, "bundle_viewer", "ViewerPass123!")
    assert client.get("/api/v1/agent/bundle.zip", headers={"Authorization": f"Bearer {v_tok}"}).status_code == 403

    # 3. Admin downloads valid, sanitized ZIP
    r = client.get("/api/v1/agent/bundle.zip", headers=ah)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"

    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(zf.namelist())
    required = {
        "aegisnode_agent_bundle/aegis_agent/agent/main.py",
        "aegisnode_agent_bundle/aegis_agent/agent/service_win.py",
        "aegisnode_agent_bundle/aegis_agent/agent/uplink.py",
        "aegisnode_agent_bundle/config/agent.json",
        "aegisnode_agent_bundle/installers/install_windows.bat",
        "aegisnode_agent_bundle/installers/uninstall_windows.bat",
        "aegisnode_agent_bundle/installers/install_linux.sh",
        "aegisnode_agent_bundle/installers/uninstall_linux.sh",
        "aegisnode_agent_bundle/launchers/start_agent.bat",
        "aegisnode_agent_bundle/launchers/start_agent.sh",
        "aegisnode_agent_bundle/requirements.txt",
        "aegisnode_agent_bundle/README.txt",
    }
    assert required.issubset(names)

    # Path traversal & secret leak checks
    for name in names:
        assert not name.startswith("/")
        assert ".." not in name.split("/")
        assert ":" not in name
        assert not name.endswith((".db", ".db-wal", ".db-shm", ".env", ".secret_key"))

    cfg = json.loads(zf.read("aegisnode_agent_bundle/config/agent.json").decode("utf-8"))
    assert cfg["node_id"] == ""
    assert cfg["api_key"] == ""
    assert "testserver" not in cfg["server_url"]
    assert "." in cfg["enroll_key"]  # short-lived JWT enrollment token, NOT static AEGIS_ENROLL_KEY
    assert cfg["enroll_key"] != "test-enroll-key-xyz"
    assert cfg["enroll_key"] != "test-secret-key-for-pytest-only-1234567890"


def test_bundle_enrollment_token_max_uses_and_multi_agent_integration(client):
    admin_tok = _login(client, "admin", "AdminStrongPass123!")
    ah = {"Authorization": f"Bearer {admin_tok}"}

    r = client.get("/api/v1/agent/bundle.zip?max_uses=2&ttl_minutes=15", headers=ah)
    assert r.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    enroll_token = json.loads(zf.read("aegisnode_agent_bundle/config/agent.json"))["enroll_key"]

    # Two client laptops enroll cleanly using the short-lived bundle token
    n1 = client.post(
        "/api/v1/nodes/register",
        json={"hostname": "wifi-laptop-1", "machine_id": "mid-wifi-1", "os_platform": "Windows", "ip_address": "192.168.1.101", "agent_service_status": "running_service"},
        headers={"X-Enroll-Key": enroll_token},
    )
    assert n1.status_code == 200
    d1 = n1.json()

    n2 = client.post(
        "/api/v1/nodes/register",
        json={"hostname": "wifi-laptop-2", "machine_id": "mid-wifi-2", "os_platform": "Linux", "ip_address": "192.168.1.102", "agent_service_status": "running_service"},
        headers={"X-Enroll-Key": enroll_token},
    )
    assert n2.status_code == 200
    d2 = n2.json()

    # 3rd device exceeds max_uses=2 and is rejected
    n3 = client.post(
        "/api/v1/nodes/register",
        json={"hostname": "wifi-laptop-3", "machine_id": "mid-wifi-3"},
        headers={"X-Enroll-Key": enroll_token},
    )
    assert n3.status_code == 401
    assert n3.json()["error_code"] == "ENROLL_KEY_INVALID"

    # Re-registering mid-wifi-1 reuses existing node without creating duplicates
    n1_again = client.post(
        "/api/v1/nodes/register",
        json={"hostname": "wifi-laptop-1", "machine_id": "mid-wifi-1"},
        headers={"X-Enroll-Key": "test-enroll-key-xyz"},
    )
    assert n1_again.status_code == 200
    assert n1_again.json()["reused"] is True
    assert n1_again.json()["node_id"] == d1["node_id"]
    d1_key = n1_again.json()["api_key"]

    # Both devices stream telemetry & diagnostics
    now = time.time_ns() // 1000
    for nid, key, ip in [(d1["node_id"], d1_key, "192.168.1.101"), (d2["node_id"], d2["api_key"], "192.168.1.102")]:
        res = client.post(
            "/api/v1/telemetry/ingest",
            json={
                "rid": f"rid-{nid[:8]}-0001",
                "ts_us": now,
                "metrics": {"cpu_percent": 22.0, "mem_percent": 48.0, "disk_latency_ms": 1.2, "disk_read_mbps": 12.0},
                "diag": {"ip_address": ip, "agent_service_status": "running_service"},
            },
            headers={"X-Node-Id": nid, "X-Api-Key": key},
        )
        assert res.status_code == 200

    nodes = client.get("/api/v1/nodes", headers=ah).json()
    by_id = {n["id"]: n for n in nodes}
    assert by_id[d1["node_id"]]["ip_address"] == "192.168.1.101"
    assert by_id[d1["node_id"]]["agent_service_status"] == "running_service"
    assert by_id[d1["node_id"]]["heartbeat_status"] == "Online"
    assert by_id[d2["node_id"]]["ip_address"] == "192.168.1.102"


def test_server_status_and_service_configs_and_graceful_stop(client, monkeypatch, tmp_path):
    admin_tok = _login(client, "admin", "AdminStrongPass123!")
    r = client.get("/api/v1/system/server-status", headers={"Authorization": f"Bearer {admin_tok}"})
    assert r.status_code == 200
    st = r.json()
    assert st["server_status"] == "Running"
    assert st["server_lan_ip"]
    assert isinstance(st["server_port"], int)
    assert "os_service" in st

    # Verify mocked OS service probe on Windows & Linux
    from app import bundle
    monkeypatch.setattr(bundle.platform, "system", lambda: "Windows")
    monkeypatch.delenv("AEGIS_RUNNING_AS_SERVICE", raising=False)
    monkeypatch.setattr(bundle.shutil, "which", lambda _: "sc")
    monkeypatch.setattr(bundle.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="STATE : 4 RUNNING", stderr=""))
    assert bundle.probe_os_service()["state"] == "running"

    monkeypatch.setattr(bundle.platform, "system", lambda: "Linux")
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(bundle.shutil, "which", lambda _: "systemctl")
    monkeypatch.setattr(bundle.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="active\n", stderr=""))
    assert bundle.probe_os_service()["state"] == "running"

    # Verify systemd unit files reference actual entry points & restart directives
    srv_unit = (ROOT_DIR / "deploy" / "aegis-server.service").read_text(encoding="utf-8")
    assert "app.main:app" in srv_unit and "--workers 1" in srv_unit and "Restart=always" in srv_unit

    agt_unit = (ROOT_DIR / "aegis_agent" / "aegis-agent.service").read_text(encoding="utf-8")
    assert "python -m agent.main" in agt_unit and "Restart=always" in agt_unit

    # Verify agent main loop honors stop_event cleanly (used by Windows Service SvcStop)
    monkeypatch.setenv("AEGIS_AGENT_LOG_DIR", str(tmp_path / "agent_logs"))
    from agent import main as agent_main
    stop_ev = threading.Event()
    out_jsonl = tmp_path / "svc_stop_test.jsonl"
    t = threading.Thread(
        target=agent_main.run,
        kwargs={"argv": ["--offline-record-only", "--record", str(out_jsonl), "--tag", "idle"], "stop_event": stop_ev},
        daemon=True,
    )
    t.start()
    deadline = time.time() + 5.0
    while not out_jsonl.exists() and time.time() < deadline:
        time.sleep(0.05)
    stop_ev.set()
    t.join(timeout=5.0)
    assert not t.is_alive()
    assert out_jsonl.exists()
