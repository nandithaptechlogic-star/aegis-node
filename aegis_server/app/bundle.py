"""Reachable LAN detection, OS service status probing, and secure Agent ZIP bundle builder."""
import io
import json
import logging
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import socket
import subprocess
import zipfile
from urllib.parse import urlparse
from fastapi import Request

from . import config as C

log = logging.getLogger("aegis.bundle")

_BLOCKED_NAMES = {"agent.json", ".env", ".secret_key", "telemetry_buffer.db", "aegis.db"}
_ALLOWED_SUFFIXES = {".py", ".txt", ".service", ".bat", ".sh", ".md", ".example"}


def detect_lan_ip() -> str:
    """Detect the central server's reachable local LAN/Wi-Fi IP without sending network packets."""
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
    return "127.0.0.1"


def resolve_reachable_server_url(request: Request | None = None) -> tuple[str, str, int]:
    """
    Determine the URL client laptops on the same Wi-Fi/LAN can actually reach.
    Rewrites localhost/127.0.0.1/testserver hosts to the detected LAN IP unless AEGIS_PUBLIC_URL is set.
    """
    if C.PUBLIC_URL:
        p = urlparse(C.PUBLIC_URL)
        port = p.port or (443 if p.scheme == "https" else 80)
        return C.PUBLIC_URL, (p.hostname or detect_lan_ip()), port

    scheme = "http"
    host = None
    port = C.SERVER_PORT
    if request is not None:
        scheme = request.headers.get("x-forwarded-proto", request.url.scheme or "http").split(",")[0].strip()
        hdr_host = request.headers.get("host", "")
        if hdr_host:
            parsed = urlparse(f"{scheme}://{hdr_host}")
            host = parsed.hostname
            port = parsed.port or (443 if scheme == "https" else 80)
        else:
            host = request.url.hostname
            port = request.url.port or C.SERVER_PORT

    lan_ip = detect_lan_ip()
    if not host or host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "testserver"):
        host = lan_ip

    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    url = f"{scheme}://{host}" if default_port else f"{scheme}://{host}:{port}"
    return url, host, port


def probe_os_service(win_name: str = "AegisNodeServer", linux_name: str = "aegis-server") -> dict:
    """Inspect OS service manager status cleanly without conflating it with process health."""
    sys_name = platform.system()
    if sys_name == "Windows":
        if os.getenv("AEGIS_RUNNING_AS_SERVICE") == "1":
            return {"installed": True, "state": "running", "manager": "windows_scm"}
        sys_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        sc_sys = os.path.join(sys_root, "System32", "sc.exe")
        sc = sc_sys if os.path.exists(sc_sys) else shutil.which("sc.exe")
        if not sc:
            return {"installed": False, "state": "unknown", "manager": "windows_scm"}
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            r = subprocess.run(
                [sc, "query", win_name],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=creationflags,
            )
            out = (r.stdout or "") + (r.stderr or "")
            if r.returncode == 1060 or "does not exist" in out.lower():
                return {"installed": False, "state": "not_installed", "manager": "windows_scm"}
            if "RUNNING" in out:
                return {"installed": True, "state": "running", "manager": "windows_scm"}
            if "STOPPED" in out:
                return {"installed": True, "state": "stopped", "manager": "windows_scm"}
            return {"installed": True, "state": "unknown", "manager": "windows_scm"}
        except Exception:
            return {"installed": False, "state": "unknown", "manager": "windows_scm"}

    if sys_name == "Linux":
        if os.getenv("INVOCATION_ID"):
            return {"installed": True, "state": "running", "manager": "systemd"}
        sctl = shutil.which("systemctl")
        if not sctl:
            return {"installed": False, "state": "unknown", "manager": "systemd"}
        try:
            r = subprocess.run([sctl, "is-active", linux_name], capture_output=True, text=True, timeout=3)
            txt = (r.stdout or "").strip().lower()
            if txt == "active":
                return {"installed": True, "state": "running", "manager": "systemd"}
            if txt in ("inactive", "failed", "deactivating"):
                return {"installed": True, "state": "stopped", "manager": "systemd"}
            return {"installed": False, "state": "not_installed", "manager": "systemd"}
        except Exception:
            return {"installed": False, "state": "unknown", "manager": "systemd"}

    return {"installed": False, "state": "unsupported", "manager": sys_name.lower()}


def _safe_arcname(rel_posix: str) -> str:
    clean = rel_posix.replace("\\", "/").lstrip("/")
    p = PurePosixPath(clean)
    if p.is_absolute() or ".." in p.parts or any(":" in part for part in p.parts):
        raise ValueError(f"Unsafe ZIP archive path rejected: {rel_posix}")
    return f"aegisnode_agent_bundle/{p.as_posix()}"


def _is_safe_source_file(path: Path) -> bool:
    name = path.name.lower()
    if name in _BLOCKED_NAMES or name.endswith((".db", ".db-wal", ".db-shm", ".pyc", ".log")):
        return False
    if any(part in ("__pycache__", "venv", ".venv", ".git", "logs") for part in path.parts):
        return False
    return path.suffix.lower() in _ALLOWED_SUFFIXES or name == "requirements.txt"


def build_agent_bundle_zip(server_url: str, enroll_token: str, agent_root: Path | None = None) -> bytes:
    """
    Build a sanitized, ready-to-install Agent ZIP bundle containing only agent code,
    a pre-filled config/agent.json with a short-lived enrollment token, and installers/launchers.
    """
    if agent_root is None:
        agent_root = Path(__file__).resolve().parent.parent.parent / "aegis_agent"
    if not agent_root.exists():
        raise FileNotFoundError(f"aegis_agent directory not found at {agent_root}")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. Copy clean aegis_agent source files (excluding installers/launchers which are placed at bundle top-level too)
        for fpath in sorted(agent_root.rglob("*")):
            if not fpath.is_file() or not _is_safe_source_file(fpath):
                continue
            rel = fpath.relative_to(agent_root).as_posix()
            if rel.startswith(("installers/", "launchers/")):
                zf.writestr(_safe_arcname(rel), fpath.read_bytes())
            else:
                zf.writestr(_safe_arcname(f"aegis_agent/{rel}"), fpath.read_bytes())

        # 2. Pre-configured agent.json (short-lived enrollment token, NO server secrets)
        agent_cfg = {
            "server_url": server_url,
            "enroll_key": enroll_token,
            "node_id": "",
            "api_key": "",
            "sample_interval": 4.0,
            "buffer_path": "telemetry_buffer.db",
        }
        zf.writestr(_safe_arcname("config/agent.json"), json.dumps(agent_cfg, indent=2) + "\n")

        # 3. Top-level requirements.txt & README.txt
        req_file = agent_root / "requirements.txt"
        req_text = req_file.read_text(encoding="utf-8") if req_file.exists() else "psutil>=5.9\nrequests>=2.31\n"
        zf.writestr(_safe_arcname("requirements.txt"), req_text)

        readme = (
            "AegisNode Client Agent Bundle\n"
            "=================================\n\n"
            f"Pre-configured Central Server: {server_url}\n"
            "Note: This bundle contains a short-lived enrollment token in config/agent.json.\n"
            "Once installed, the agent registers this machine and replaces the token with a device-specific API key.\n\n"
            "Windows (Automatic Background Service - Recommended):\n"
            "  1. Extract this entire ZIP to a permanent folder (e.g., C:\\AegisNodeAgent).\n"
            "  2. Right-click installers\\install_windows.bat -> Run as administrator.\n"
            "  3. To test in foreground without installing a service: run launchers\\start_agent.bat\n\n"
            "Linux (Automatic systemd Service - Recommended):\n"
            "  1. unzip this bundle and cd into aegisnode_agent_bundle/\n"
            "  2. sudo bash installers/install_linux.sh\n"
            "  3. To test in foreground: bash launchers/start_agent.sh\n"
        )
        zf.writestr(_safe_arcname("README.txt"), readme)

    return buf.getvalue()
