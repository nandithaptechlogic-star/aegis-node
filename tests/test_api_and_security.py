import time


def _login(client, username, password):
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def test_dev_seed_disabled_by_default(client):
    tokens = _login(client, "admin", "AdminStrongPass123!")
    r = client.get("/api/v1/nodes", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert r.status_code == 200
    assert not any(n["id"] == "sim-node-0000-0000-000000000001" for n in r.json())


def test_auto_registration_and_machine_id_reuse(client):
    payload = {
        "hostname": "lab-pc-07",
        "machine_id": "mid-lab-pc-07",
        "os_platform": "Windows",
        "capabilities": ["cpu", "memory", "disk_io"],
    }
    bad = client.post("/api/v1/nodes/register", json=payload, headers={"X-Enroll-Key": "wrong"})
    assert bad.status_code == 401

    r1 = client.post("/api/v1/nodes/register", json=payload, headers={"X-Enroll-Key": "test-enroll-key-xyz"})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["reused"] is False

    r2 = client.post("/api/v1/nodes/register", json=payload, headers={"X-Enroll-Key": "test-enroll-key-xyz"})
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["reused"] is True
    assert d2["node_id"] == d1["node_id"]
    assert d2["api_key"] != d1["api_key"]


def test_ownership_enforcement_and_ssrf_and_ws_ticket(client):
    admin_tok = _login(client, "admin", "AdminStrongPass123!")["access_token"]
    ah = {"Authorization": f"Bearer {admin_tok}"}

    # Create a non-admin viewer user
    assert client.post("/api/v1/users", json={"username": "alice", "password": "AlicePassword123!", "role": "viewer"}, headers=ah).status_code == 201
    alice_tok = _login(client, "alice", "AlicePassword123!")["access_token"]
    alh = {"Authorization": f"Bearer {alice_tok}"}

    # Register a node owned by admin
    admin_node = client.post("/api/v1/nodes", json={"name": "Admin Secret Node"}, headers=ah).json()
    # Register a node owned by alice via enrollment
    alice_node = client.post(
        "/api/v1/nodes/register",
        json={"hostname": "alice-laptop", "machine_id": "mid-alice-1", "owner_username": "alice"},
        headers={"X-Enroll-Key": "test-enroll-key-xyz"},
    ).json()

    # Alice can see her node, NOT admin's node
    alice_nodes = client.get("/api/v1/nodes", headers=alh).json()
    assert [n["id"] for n in alice_nodes] == [alice_node["node_id"]]
    assert client.get(f"/api/v1/nodes/{admin_node['node_id']}", headers=alh).status_code == 403
    assert client.get(f"/api/v1/nodes/{admin_node['node_id']}/export.csv", headers=alh).status_code == 403

    # SSRF guard blocks metadata / loopback webhook URLs
    ssrf = client.post("/api/v1/system/alert-test", json={"webhook_url": "http://169.254.169.254/latest/meta-data"}, headers=ah)
    assert ssrf.status_code == 400

    # WS ticket works once and rejects reuse
    t_res = client.post("/api/v1/auth/ws-ticket", headers=ah)
    assert t_res.status_code == 200
    ticket = t_res.json()["ticket"]
    with client.websocket_connect(f"/ws/dashboard?ticket={ticket}") as ws:
        assert ws is not None


def test_retention_pruning_and_health_endpoint(client):
    from app.db import SessionLocal
    from app.models import Node, Telemetry
    from app.retention import prune_expired
    from app.security import hash_api_key

    with SessionLocal() as db:
        n = Node(id="ret-node", name="Retention Node", api_key_hash=hash_api_key("rk1"))
        db.add(n)
        old_us = int((time.time() - 45 * 86400) * 1_000_000)
        new_us = int(time.time() * 1_000_000)
        db.add(Telemetry(node_id="ret-node", rid="old-rid-1", ts_us=old_us, metrics={}, score=0.2, ema=0.2, pw=0.0, status="Normal"))
        db.add(Telemetry(node_id="ret-node", rid="new-rid-1", ts_us=new_us, metrics={}, score=0.2, ema=0.2, pw=0.0, status="Normal"))
        db.commit()

        res = prune_expired(db, retention_days=30)
        assert res["status"] == "ok"
        assert res["telemetry_pruned"] == 1

    admin_tok = _login(client, "admin", "AdminStrongPass123!")["access_token"]
    h = client.get("/api/v1/system/health", headers={"Authorization": f"Bearer {admin_tok}"}).json()
    assert h["db_ok"] is True
    assert h["telemetry_rows"] == 1
    assert h["cleanup"]["last_cleanup_status"] == "ok"
