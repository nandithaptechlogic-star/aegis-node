import time
from types import SimpleNamespace
import requests


def _assert_error_shape(body: dict, expected_code: str, expected_component: str):
    assert body["error_code"] == expected_code
    assert body["component"] == expected_component
    assert isinstance(body["message"], str) and len(body["message"]) > 0
    assert isinstance(body["hint"], str) and len(body["hint"]) > 0


def test_server_structured_error_responses(client):
    # 1. ENROLL_KEY_INVALID
    r = client.post(
        "/api/v1/nodes/register",
        json={"hostname": "bad-enroll", "machine_id": "mid-bad"},
        headers={"X-Enroll-Key": "wrong-key"},
    )
    assert r.status_code == 401
    _assert_error_shape(r.json(), "ENROLL_KEY_INVALID", "aegis_server.enroll")

    # 2. AGENT_AUTH_INVALID (missing or invalid headers)
    r = client.post(
        "/api/v1/telemetry/ingest",
        json={"rid": "rid-12345678", "ts_us": 1000, "metrics": {}},
        headers={"X-Node-Id": "missing", "X-Api-Key": "bad"},
    )
    assert r.status_code == 401
    _assert_error_shape(r.json(), "AGENT_AUTH_INVALID", "aegis_server.ingest")

    # 3. TELEMETRY_SCHEMA_INVALID (422 with field error details)
    reg = client.post(
        "/api/v1/nodes/register",
        json={"hostname": "diag-pc", "machine_id": "mid-diag-pc"},
        headers={"X-Enroll-Key": "test-enroll-key-xyz"},
    ).json()
    r = client.post(
        "/api/v1/telemetry/ingest",
        json={"rid": "short", "ts_us": "not-an-int", "metrics": {}},
        headers={"X-Node-Id": reg["node_id"], "X-Api-Key": reg["api_key"]},
    )
    assert r.status_code == 422
    body = r.json()
    _assert_error_shape(body, "TELEMETRY_SCHEMA_INVALID", "aegis_server.ingest")
    assert len(body.get("errors", [])) >= 1

    # 4. MODEL_RETRAIN_SKIPPED
    tok = client.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminStrongPass123!"}).json()["access_token"]
    r = client.post("/api/v1/model/retrain", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 409
    _assert_error_shape(r.json(), "MODEL_RETRAIN_SKIPPED", "aegis_server.ml")

    # 5. AGENT diag persistence surfaced on node detail
    ing = client.post(
        "/api/v1/telemetry/ingest",
        json={
            "rid": "diag-rid-00000001",
            "ts_us": time.time_ns() // 1000,
            "metrics": {"cpu_percent": 15.0, "mem_percent": 45.0},
            "diag": {"unavailable_sensors": ["fan_rpm", "smart"], "last_error_code": "SENSOR_UNAVAILABLE"},
        },
        headers={"X-Node-Id": reg["node_id"], "X-Api-Key": reg["api_key"]},
    )
    assert ing.status_code == 200
    detail = client.get(f"/api/v1/nodes/{reg['node_id']}", headers={"Authorization": f"Bearer {tok}"}).json()
    assert detail["last_diag"]["unavailable_sensors"] == ["fan_rpm", "smart"]

    # 6. WS_TICKET_EXPIRED on reused/invalid ticket
    import pytest
    from app.errors import AegisError
    from app.security import consume_ws_ticket

    with pytest.raises(AegisError) as exc_info:
        consume_ws_ticket("wst_expired_or_reused")
    assert exc_info.value.error_code == "WS_TICKET_EXPIRED"


def test_agent_uplink_and_collector_error_mapping(monkeypatch):
    from agent.config import Config
    from agent.errors import (
        AGENT_AUTH_INVALID,
        ENROLL_KEY_INVALID,
        SENSOR_UNAVAILABLE,
        SERVER_UNREACHABLE,
        TELEMETRY_SCHEMA_INVALID,
    )
    from agent.uplink import Uplink
    from agent.collector import Collector

    cfg = Config(server_url="http://127.0.0.1:9999", enroll_key="bad-enroll", hostname="test-host", machine_id="m-1")
    up = Uplink(cfg)

    # 1. SERVER_UNREACHABLE
    def _raise_conn(*args, **kwargs):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(up.s, "post", _raise_conn)
    assert up.register(["cpu"]) is False
    assert up.last_error.error_code == SERVER_UNREACHABLE

    assert up.send([{"rid": "r12345678", "ts_us": 1, "metrics": {}}]) == "retry"
    assert up.last_error.error_code == SERVER_UNREACHABLE

    # 2. ENROLL_KEY_INVALID from server JSON
    monkeypatch.setattr(
        up.s,
        "post",
        lambda *a, **kw: SimpleNamespace(
            ok=False,
            status_code=401,
            url="http://127.0.0.1:9999/api/v1/nodes/register",
            text="",
            json=lambda: {"error_code": ENROLL_KEY_INVALID, "component": "aegis_server.enroll", "message": "Bad key", "hint": "Fix key"},
        ),
    )
    assert up.register(["cpu"]) is False
    assert up.last_error.error_code == ENROLL_KEY_INVALID

    # 3. AGENT_AUTH_INVALID & TELEMETRY_SCHEMA_INVALID on send
    monkeypatch.setattr(
        up.s,
        "post",
        lambda *a, **kw: SimpleNamespace(ok=False, status_code=401, url="/ingest", text="Unauthorized", json=lambda: {}),
    )
    assert up.send([{"rid": "r12345678", "ts_us": 1, "metrics": {}}]) == "retry"
    assert up.last_error.error_code == AGENT_AUTH_INVALID

    monkeypatch.setattr(
        up.s,
        "post",
        lambda *a, **kw: SimpleNamespace(ok=False, status_code=422, url="/ingest", text="Unprocessable", json=lambda: {}),
    )
    assert up.send([{"rid": "r12345678", "ts_us": 1, "metrics": {}}]) == "drop"
    assert up.last_error.error_code == TELEMETRY_SCHEMA_INVALID

    # 4. Collector SENSOR_UNAVAILABLE diagnostics
    col = Collector()
    col._warn_sensor("fan_rpm", "absent", "check hardware")
    diag = col.diagnostics()
    assert "fan_rpm" in diag["unavailable_sensors"]
    assert col.sensor_warnings["fan_rpm"].error_code == SENSOR_UNAVAILABLE
