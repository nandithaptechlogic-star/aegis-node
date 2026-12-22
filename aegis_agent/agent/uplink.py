"""REST client: API-key authenticated (optionally over mTLS) with structured errors & auto-registration."""
import logging
import os
import platform
import socket
import requests
from .errors import (
    AGENT_AUTH_INVALID,
    ENROLL_KEY_INVALID,
    SERVER_UNREACHABLE,
    TELEMETRY_SCHEMA_INVALID,
    AgentError,
    parse_server_error,
)

log = logging.getLogger("aegis.uplink")


def detect_local_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return None


def detect_service_status() -> str:
    if os.getenv("AEGIS_RUNNING_AS_SERVICE") == "1" or os.getenv("INVOCATION_ID"):
        return "running_service"
    return "foreground_process"


class Uplink:
    PERMANENT = {400, 413, 422}  # malformed payload: retrying will never succeed

    def __init__(self, cfg):
        self.cfg = cfg
        self.base = cfg.server_url.rstrip("/")
        self.s = requests.Session()
        self._apply_node_headers()
        if cfg.ca_bundle:
            self.s.verify = cfg.ca_bundle
        if cfg.client_cert:
            self.s.cert = (cfg.client_cert, cfg.client_key) if cfg.client_key else cfg.client_cert
        self.timeout = cfg.request_timeout
        self.last_error: AgentError | None = None

    def _apply_node_headers(self):
        if self.cfg.node_id and self.cfg.api_key:
            self.s.headers.update({"X-Node-Id": self.cfg.node_id, "X-Api-Key": self.cfg.api_key})

    def last_error_dict(self) -> dict:
        if not self.last_error:
            return {}
        return {
            "last_error_code": self.last_error.error_code,
            "last_error_msg": self.last_error.message,
        }

    def runtime_diag(self, base_diag: dict | None = None) -> dict:
        d = dict(base_diag or {})
        d.update(self.last_error_dict())
        ip = detect_local_ip()
        if ip:
            d["ip_address"] = ip
        d["agent_service_status"] = detect_service_status()
        return d

    def register(self, capabilities: list[str]) -> bool:
        """Auto-register this machine with the central server using an enrollment token or key."""
        if not self.cfg.enroll_key:
            return False
        payload = {
            "name": self.cfg.hostname,
            "hostname": self.cfg.hostname,
            "machine_id": self.cfg.machine_id,
            "os_platform": platform.system(),
            "ip_address": detect_local_ip(),
            "agent_service_status": detect_service_status(),
            "capabilities": capabilities,
            "owner_username": self.cfg.owner_username or None,
        }
        try:
            r = self.s.post(
                f"{self.base}/api/v1/nodes/register",
                json=payload,
                headers={"X-Enroll-Key": self.cfg.enroll_key},
                timeout=self.timeout,
            )
        except requests.RequestException as e:
            self.last_error = AgentError(
                error_code=SERVER_UNREACHABLE,
                component="aegis_agent.uplink",
                message=f"Cannot reach {self.base} for registration ({e.__class__.__name__}).",
                hint="Check server_url IP/port, Wi-Fi connectivity, firewall rules, or start aegis_server.",
            )
            log.warning("%s", self.last_error)
            return False

        if not r.ok:
            self.last_error = parse_server_error(
                r,
                default_code=ENROLL_KEY_INVALID,
                default_component="aegis_agent.uplink",
                default_hint="Check enrollment token / AEGIS_ENROLL_KEY matches between server and agent.",
            )
            log.error("%s", self.last_error)
            return False

        data = r.json()
        self.cfg.node_id = data["node_id"]
        self.cfg.api_key = data["api_key"]
        self._apply_node_headers()
        self.last_error = None
        log.info("Registered node=%s hostname=%s reused=%s", self.cfg.node_id, self.cfg.hostname, data.get("reused"))
        return True

    def send(self, records: list[dict], diag: dict | None = None) -> str:
        """Returns 'ok' (delete from buffer), 'drop' (poison batch, delete), or 'retry' (keep)."""
        full_diag = self.runtime_diag(diag)
        try:
            if len(records) == 1:
                body = dict(records[0])
                body["diag"] = full_diag
                r = self.s.post(f"{self.base}/api/v1/telemetry/ingest", json=body, timeout=self.timeout)
            else:
                body = {"records": records, "diag": full_diag}
                r = self.s.post(f"{self.base}/api/v1/telemetry/batch", json=body, timeout=self.timeout)
        except requests.RequestException as e:
            self.last_error = AgentError(
                error_code=SERVER_UNREACHABLE,
                component="aegis_agent.uplink",
                message=f"Cannot reach {self.base} ({e.__class__.__name__}); buffering locally in SQLite WAL.",
                hint="Verify server_url and network reachability; buffered records will drain automatically.",
            )
            log.warning("%s", self.last_error)
            return "retry"

        if r.ok:
            self.last_error = None
            return "ok"

        if r.status_code in self.PERMANENT:
            self.last_error = parse_server_error(
                r,
                default_code=TELEMETRY_SCHEMA_INVALID,
                default_component="aegis_agent.uplink",
                default_hint="Telemetry payload rejected; inspect collector output.",
            )
            log.error("%s -- dropping poison batch", self.last_error)
            return "drop"

        default_code = AGENT_AUTH_INVALID if r.status_code in (401, 403) else SERVER_UNREACHABLE
        default_hint = (
            "Verify node_id and api_key in agent.json or re-enroll with a fresh Agent ZIP."
            if r.status_code in (401, 403)
            else "Server returned transient error; retrying from local buffer."
        )
        self.last_error = parse_server_error(r, default_code, "aegis_agent.uplink", default_hint)
        log.warning("%s", self.last_error)
        return "retry"
