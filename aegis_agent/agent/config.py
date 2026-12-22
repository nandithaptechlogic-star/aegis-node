"""Agent configuration: JSON file (AEGIS_AGENT_CONFIG) overridden by environment variables."""
import hashlib
import json
import os
import platform
import socket
import uuid
from dataclasses import asdict, dataclass, fields


def default_machine_id() -> str:
    """Return a stable per-machine identifier for deduplicated auto-registration."""
    for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        if os.path.exists(path):
            try:
                val = open(path, "r", encoding="utf-8").read().strip()
                if val:
                    return val
            except Exception:
                pass
    if platform.system() == "Windows":
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography")
            val, _ = winreg.QueryValueEx(key, "MachineGuid")
            if val:
                return str(val).strip()
        except Exception:
            pass
    raw = f"{socket.gethostname()}-{uuid.getnode()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


@dataclass
class Config:
    server_url: str = "http://127.0.0.1:8000"
    enroll_key: str = ""          # shared enrollment key for zero-touch first-run registration
    node_id: str = ""             # device UUID issued by the server
    api_key: str = ""             # node-scoped API key
    hostname: str = ""
    machine_id: str = ""
    owner_username: str = ""
    sample_interval: float = 4.0  # seconds (3-5 recommended)
    batch_size: int = 100         # records per backlog chunk (50-100)
    max_batches_per_cycle: int = 5
    buffer_path: str = "telemetry_buffer.db"
    buffer_max_rows: int = 500_000
    request_timeout: float = 8.0
    ca_bundle: str = ""
    client_cert: str = ""
    client_key: str = ""
    smart_interval: float = 600.0
    error_scan_interval: float = 60.0
    workload_tag: str = ""
    record_path: str = ""


def config_path() -> str:
    env_path = os.getenv("AEGIS_AGENT_CONFIG")
    if env_path:
        return env_path
    if os.path.exists("agent.json"):
        return "agent.json"
    if os.path.exists(os.path.join("config", "agent.json")):
        return os.path.join("config", "agent.json")
    agent_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    bundle_cfg = os.path.abspath(os.path.join(agent_root, "..", "config", "agent.json"))
    if os.path.exists(bundle_cfg):
        return bundle_cfg
    local_cfg = os.path.join(agent_root, "agent.json")
    if os.path.exists(local_cfg):
        return local_cfg
    return "agent.json"


def save(cfg: Config, path: str | None = None, clear_enroll_key: bool = True) -> str:
    target = path or config_path()
    os.makedirs(os.path.dirname(os.path.abspath(target)) or ".", exist_ok=True)
    if clear_enroll_key and cfg.node_id and cfg.api_key:
        cfg.enroll_key = ""
    payload = asdict(cfg)
    with open(target, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    return target


def load(require_auth: bool = True) -> Config:
    data = {}
    path = config_path()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    cfg = Config()
    for fl in fields(Config):
        env = os.getenv("AEGIS_" + fl.name.upper())
        val = env if env is not None else data.get(fl.name, getattr(cfg, fl.name))
        setattr(cfg, fl.name, fl.type(val) if fl.type in (int, float) else val)

    if not cfg.hostname:
        cfg.hostname = socket.gethostname()
    if not cfg.machine_id:
        cfg.machine_id = default_machine_id()

    if require_auth and (not cfg.node_id or not cfg.api_key) and not cfg.enroll_key:
        raise SystemExit(
            "Provide (node_id + api_key) or enroll_key in agent.json / AEGIS_ENROLL_KEY for auto-registration."
        )
    return cfg
