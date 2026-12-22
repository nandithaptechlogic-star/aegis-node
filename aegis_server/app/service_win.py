"""
Windows Service wrapper for AegisNode Central Server.
Runs Uvicorn (single worker, app.main:app) in the background with rotating logs and clean shutdown.
Manage via deploy/windows/*.bat or:
  python -m app.service_win --startup auto install
  python -m app.service_win start
"""
import os
import site
import sys
import threading

if os.name != "nt":
    raise SystemExit("app.service_win is only supported on Windows.")

_SERVER_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _SERVER_ROOT not in sys.path:
    sys.path.insert(0, _SERVER_ROOT)

_REPO_VENV = os.path.abspath(os.path.join(_SERVER_ROOT, "..", ".venv"))
_REPO_SP = os.path.join(_REPO_VENV, "Lib", "site-packages")
if os.path.isdir(_REPO_SP):
    if _REPO_SP not in sys.path:
        site.addsitedir(_REPO_SP)
    _dll_dir = os.path.join(_REPO_SP, "pywin32_system32")
    if os.path.isdir(_dll_dir) and hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(_dll_dir)
        except OSError:
            pass

try:
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil
except ImportError as exc:
    raise SystemExit(
        f"pywin32 is required to run AegisNodeServer as a Windows Service ({exc}). "
        "Run: pip install pywin32"
    )


def _load_env_file(path: str):
    if not path or not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


class AegisNodeServerService(win32serviceutil.ServiceFramework):
    _svc_name_ = "AegisNodeServer"
    _svc_display_name_ = "AegisNode Central Server"
    _svc_description_ = (
        "Central FastAPI telemetry ingestion, calibrated Isolation Forest + TreeSHAP analytics, "
        "and WebSocket operations console for AegisNode."
    )
    _venv_svc_exe = os.path.join(sys.prefix, "pythonservice.exe")
    if os.path.exists(_venv_svc_exe):
        _exe_name_ = _venv_svc_exe

    def __init__(self, args):
        super().__init__(args)
        self._win_stop = win32event.CreateEvent(None, 0, 0, None)
        self._server = None

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        if self._server is not None:
            self._server.should_exit = True
        win32event.SetEvent(self._win_stop)

    def SvcDoRun(self):
        self.ReportServiceStatus(win32service.SERVICE_RUNNING)
        server_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        repo_root = os.path.abspath(os.path.join(server_dir, ".."))
        os.chdir(server_dir)
        if server_dir not in sys.path:
            sys.path.insert(0, server_dir)

        env_candidates = [
            os.getenv("AEGIS_SERVER_ENV_FILE", ""),
            os.path.join(server_dir, ".env"),
            os.path.join(repo_root, ".env"),
        ]
        for candidate in env_candidates:
            if candidate and os.path.exists(candidate):
                _load_env_file(candidate)
                break

        os.environ["AEGIS_RUNNING_AS_SERVICE"] = "1"
        if not os.getenv("AEGIS_LOG_DIR"):
            os.environ["AEGIS_LOG_DIR"] = os.path.join(server_dir, "logs")

        servicemanager.LogInfoMsg("AegisNodeServer service starting.")
        try:
            import uvicorn
            from app import config as C
            from app.logging_setup import configure_logging

            configure_logging()
            C.validate_production_config()

            host = os.getenv("AEGIS_HOST", "0.0.0.0")
            port = int(os.getenv("AEGIS_SERVER_PORT", str(C.SERVER_PORT)))
            uv_cfg = uvicorn.Config(
                "app.main:app",
                host=host,
                port=port,
                workers=1,
                proxy_headers=True,
                forwarded_allow_ips="*",
                log_config=None,
            )
            self._server = uvicorn.Server(uv_cfg)
            self._server.run()
        except Exception as e:
            servicemanager.LogErrorMsg(f"AegisNodeServer service failed: {e}")
            raise
        finally:
            servicemanager.LogInfoMsg("AegisNodeServer service stopped.")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(AegisNodeServerService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        win32serviceutil.HandleCommandLine(AegisNodeServerService)
