"""
Windows Service wrapper for AegisNode Edge Agent.
Install / manage via installers/install_windows.bat or:
  python -m agent.service_win install
  python -m agent.service_win start
"""
import os
import site
import sys
import threading

if os.name != "nt":
    raise SystemExit("agent.service_win is only supported on Windows.")

_AGENT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _AGENT_ROOT not in sys.path:
    sys.path.insert(0, _AGENT_ROOT)

for _venv_cand in (
    os.path.abspath(os.path.join(_AGENT_ROOT, "..", "venv")),
    os.path.abspath(os.path.join(_AGENT_ROOT, "..", ".venv")),
):
    _sp = os.path.join(_venv_cand, "Lib", "site-packages")
    if os.path.isdir(_sp):
        if _sp not in sys.path:
            site.addsitedir(_sp)
        _dll_dir = os.path.join(_sp, "pywin32_system32")
        if os.path.isdir(_dll_dir) and hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(_dll_dir)
            except OSError:
                pass
        break

try:
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil
except ImportError as exc:
    raise SystemExit(
        f"pywin32 is required to run AegisNodeAgent as a Windows Service ({exc}). "
        "Run: pip install pywin32"
    )


class AegisNodeAgentService(win32serviceutil.ServiceFramework):
    _svc_name_ = "AegisNodeAgent"
    _svc_display_name_ = "AegisNode Telemetry Agent"
    _svc_description_ = (
        "Collects local hardware health telemetry, persists to an offline SQLite WAL buffer, "
        "and streams to the central AegisNode server."
    )
    _venv_svc_exe = os.path.join(sys.prefix, "pythonservice.exe")
    if os.path.exists(_venv_svc_exe):
        _exe_name_ = _venv_svc_exe

    def __init__(self, args):
        super().__init__(args)
        self._stop_event = threading.Event()
        self._win_stop = win32event.CreateEvent(None, 0, 0, None)

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        self._stop_event.set()
        win32event.SetEvent(self._win_stop)

    def SvcDoRun(self):
        self.ReportServiceStatus(win32service.SERVICE_RUNNING)
        os.environ["AEGIS_RUNNING_AS_SERVICE"] = "1"
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        os.chdir(base_dir)
        if base_dir not in sys.path:
            sys.path.insert(0, base_dir)
        bundle_cfg = os.path.abspath(os.path.join(base_dir, "..", "config", "agent.json"))
        local_cfg = os.path.abspath(os.path.join(base_dir, "agent.json"))
        if not os.getenv("AEGIS_AGENT_CONFIG"):
            if os.path.exists(bundle_cfg):
                os.environ["AEGIS_AGENT_CONFIG"] = bundle_cfg
            elif os.path.exists(local_cfg):
                os.environ["AEGIS_AGENT_CONFIG"] = local_cfg
        if not os.getenv("AEGIS_AGENT_LOG_DIR"):
            os.environ["AEGIS_AGENT_LOG_DIR"] = os.path.join(base_dir, "logs")

        servicemanager.LogInfoMsg("AegisNodeAgent service starting.")
        try:
            from agent.main import run
            run(argv=[], stop_event=self._stop_event)
        except Exception as e:
            servicemanager.LogErrorMsg(f"AegisNodeAgent service crashed: {e}")
            raise
        finally:
            servicemanager.LogInfoMsg("AegisNodeAgent service stopped.")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(AegisNodeAgentService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        win32serviceutil.HandleCommandLine(AegisNodeAgentService)
