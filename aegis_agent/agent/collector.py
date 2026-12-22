import json
import logging
import os
import platform
import shutil
import subprocess
import time
import uuid
import psutil
from .errors import SENSOR_UNAVAILABLE, AgentError

log = logging.getLogger("aegis.collector")
IS_WIN = platform.system() == "Windows"
IS_LINUX = platform.system() == "Linux"


def _safe(fn, default=None):
    try:
        return fn()
    except Exception as e:
        log.debug("sensor failure %s: %s", getattr(fn, "__name__", fn), e)
        return default


def _cpu_temp():
    if hasattr(psutil, "sensors_temperatures"):
        t = psutil.sensors_temperatures()
        for key in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu-thermal", "acpitz"):
            if key in t and t[key]:
                return max(e.current for e in t[key])
        vals = [e.current for lst in t.values() for e in lst]
        if vals:
            return max(vals)
    if IS_WIN:
        try:
            import wmi
            try:
                zones = wmi.WMI(namespace="root\\wmi").MSAcpi_ThermalZoneTemperature()
                if zones:
                    return max(z.CurrentTemperature / 10.0 - 273.15 for z in zones)
            except Exception:
                pass
            try:
                perf = wmi.WMI().Win32_PerfFormattedData_Counters_ThermalZoneInformation()
                if perf:
                    temps = [p.Temperature - 273.15 for p in perf if getattr(p, "Temperature", None)]
                    if temps and any(t > 0 for t in temps):
                        return max(temps)
            except Exception:
                pass
            for ns in ("root\\LibreHardwareMonitor", "root\\OpenHardwareMonitor"):
                try:
                    s = wmi.WMI(namespace=ns).Sensor(SensorType="Temperature")
                    temps = [float(x.Value) for x in s if "cpu" in x.Name.lower()]
                    if temps:
                        return max(temps)
                except Exception:
                    pass
        except Exception as e:
            log.debug("Windows temp collector error: %s", e)
    return None


def _fan_rpm():
    if hasattr(psutil, "sensors_fans"):
        fans = psutil.sensors_fans()
        vals = [f.current for lst in fans.values() for f in lst]
        if vals:
            return max(vals)
    if IS_WIN:
        import wmi
        for ns in ("root\\LibreHardwareMonitor", "root\\OpenHardwareMonitor"):
            try:
                s = wmi.WMI(namespace=ns).Sensor(SensorType="Fan")
                if s:
                    return max(float(x.Value) for x in s)
            except Exception:
                continue
    return None


def _vcore():
    if IS_WIN:
        import wmi
        for ns in ("root\\OpenHardwareMonitor", "root\\LibreHardwareMonitor"):
            try:
                s = [x for x in wmi.WMI(namespace=ns).Sensor(SensorType="Voltage") if "core" in x.Name.lower()]
                if s:
                    return float(s[0].Value)
            except Exception:
                continue
    return None


def _read_pgmajfault() -> int | None:
    """Read Linux /proc/vmstat pgmajfault cumulative counter."""
    if not IS_LINUX or not os.path.exists("/proc/vmstat"):
        return None
    try:
        with open("/proc/vmstat", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("pgmajfault "):
                    return int(line.split()[1])
    except Exception as e:
        log.debug("pgmajfault read error: %s", e)
    return None


def _read_smartctl_json() -> dict | None:
    """Query physical drive SMART health via smartctl -a -j (SATA & NVMe)."""
    smartctl = shutil.which("smartctl")
    if not smartctl:
        return None
    try:
        scan = subprocess.run([smartctl, "--scan", "-j"], capture_output=True, text=True, timeout=8)
        devices = []
        if scan.stdout:
            data = json.loads(scan.stdout)
            devices = [d.get("name") for d in data.get("devices", []) if d.get("name")]
        if not devices:
            return None

        tot = {"smart_reallocated": 0, "smart_pending": 0, "smart_crc": 0}
        found = False
        for dev in devices:
            res = subprocess.run([smartctl, "-a", "-j", dev], capture_output=True, text=True, timeout=10)
            if not res.stdout:
                continue
            info = json.loads(res.stdout)
            ata_table = info.get("ata_smart_attributes", {}).get("table", [])
            for attr in ata_table:
                aid = attr.get("id")
                raw_val = attr.get("raw", {}).get("value")
                if raw_val is None:
                    continue
                if aid == 5:
                    tot["smart_reallocated"] += int(raw_val)
                    found = True
                elif aid == 197:
                    tot["smart_pending"] += int(raw_val)
                    found = True
                elif aid == 199:
                    tot["smart_crc"] += int(raw_val)
                    found = True

            nvme = info.get("nvme_smart_health_information_log")
            if isinstance(nvme, dict):
                tot["smart_reallocated"] += int(nvme.get("media_errors", 0))
                tot["smart_pending"] += int(nvme.get("num_err_log_entries", 0))
                found = True

        return tot if found else None
    except Exception as e:
        log.debug("smartctl JSON fallback unavailable: %s", e)
        return None


class Collector:
    def __init__(self, smart_interval=600.0, error_scan_interval=60.0):
        self.smart_interval, self.error_interval = smart_interval, error_scan_interval
        self._t = time.monotonic()
        self._disk = psutil.disk_io_counters()
        stats = psutil.cpu_stats()
        self._ints = stats.interrupts
        self._ctx = stats.ctx_switches
        sw = psutil.swap_memory()
        self._swap = (sw.sin, sw.sout)
        self._pgmajfault = _read_pgmajfault()
        self._smart = {"smart_reallocated": None, "smart_pending": None, "smart_crc": None}
        self._prev_smart = dict(self._smart)
        self._smart_t = 0.0
        self._errs, self._errs_t = 0, 0.0
        self._boot_time = _safe(psutil.boot_time, 0.0) or 0.0
        self._prev_mem_pct = psutil.virtual_memory().percent
        fr = _safe(psutil.cpu_freq)
        self._max_freq = fr.max if fr and fr.max else None
        self.sensor_warnings: dict[str, AgentError] = {}
        psutil.cpu_percent(percpu=True)
        psutil.cpu_times_percent(interval=None)

    def _warn_sensor(self, sensor: str, message: str, hint: str):
        if sensor not in self.sensor_warnings:
            err = AgentError(
                error_code=SENSOR_UNAVAILABLE,
                component="aegis_agent.collector",
                message=f"{sensor}: {message}",
                hint=hint,
            )
            self.sensor_warnings[sensor] = err
            log.info("%s", err)

    def _clear_sensor(self, sensor: str):
        self.sensor_warnings.pop(sensor, None)

    def diagnostics(self) -> dict:
        return {
            "unavailable_sensors": sorted(self.sensor_warnings.keys()),
            "sensor_hints": {k: v.hint for k, v in self.sensor_warnings.items()},
        }

    def _smart_attrs(self):
        now = time.monotonic()
        if now - self._smart_t < self.smart_interval:
            return self._smart
        self._smart_t = now

        parsed = _read_smartctl_json()
        if parsed is None:
            try:
                from pySMART import DeviceList
                tot = {"smart_reallocated": 0, "smart_pending": 0, "smart_crc": 0}
                names = {5: "smart_reallocated", 197: "smart_pending", 199: "smart_crc"}
                found = False
                for dev in DeviceList().devices:
                    for a in (dev.attributes or []):
                        if a is not None and a.num in names:
                            tot[names[a.num]] += int(str(a.raw).split()[0])
                            found = True
                if found:
                    parsed = tot
            except Exception as e:
                log.debug("pySMART unavailable: %s", e)

        if parsed is not None:
            self._smart = parsed
            self._clear_sensor("smart")
        else:
            self._warn_sensor(
                "smart",
                "SMART attributes unavailable; storing None safely.",
                "Install smartmontools (smartctl) and run as Administrator/root for drive SMART metrics.",
            )
        return self._smart

    def _smart_deltas(self, curr_smart: dict) -> dict:
        deltas = {}
        for key in ("smart_reallocated", "smart_pending", "smart_crc"):
            delta_key = f"{key}_delta"
            cur = curr_smart.get(key)
            prev = self._prev_smart.get(key)
            if cur is None:
                deltas[delta_key] = None
            elif prev is None:
                deltas[delta_key] = 0.0
            else:
                # Guard against drive resets/counter wraps creating fake negative spikes
                deltas[delta_key] = float(max(0, cur - prev))
            if cur is not None:
                self._prev_smart[key] = cur
        return deltas

    def _error_count(self):
        now = time.monotonic()
        if now - self._errs_t < self.error_interval:
            return self._errs
        self._errs_t = now
        secs = int(self.error_interval)
        try:
            if IS_WIN:
                q = f"*[System[(Level=1 or Level=2) and TimeCreated[timediff(@SystemTime) <= {secs*1000}]]]"
                out = subprocess.run(["wevtutil", "qe", "System", f"/q:{q}", "/f:xml", "/c:200"],
                                     capture_output=True, text=True, timeout=10).stdout
                self._errs = out.count("<Event ")
            elif IS_LINUX:
                out = subprocess.run(["journalctl", "-k", "-p", "err", "--since", f"-{secs}s", "--no-pager", "-q"],
                                     capture_output=True, text=True, timeout=10).stdout
                self._errs = len([l for l in out.splitlines() if l.strip()])
        except Exception as e:
            log.debug("error scan failed: %s", e)
        return self._errs

    def capabilities(self) -> list[str]:
        caps = ["cpu", "memory", "disk_io"]
        if _safe(_cpu_temp) is not None:
            caps.append("temp")
        if _safe(_fan_rpm) is not None:
            caps.append("fan")
        if _safe(_vcore) is not None:
            caps.append("vcore")
        bat = _safe(psutil.sensors_battery) if hasattr(psutil, "sensors_battery") else None
        if bat is not None:
            caps.append("battery")
        if IS_LINUX and os.path.exists("/proc/vmstat"):
            caps.append("vmstat")
        smart = self._smart_attrs()
        if any(smart.get(k) is not None for k in ("smart_reallocated", "smart_pending")):
            caps.append("smart")
        return caps

    def sample(self) -> dict:
        now = time.monotonic()
        dt = max(now - self._t, 1e-3)
        self._t = now
        m = {}

        per_core = psutil.cpu_percent(percpu=True)
        m["cpu_percent"] = sum(per_core) / len(per_core)
        m["cpu_per_core"] = per_core
        fr = _safe(psutil.cpu_freq)
        m["cpu_freq_mhz"] = fr.current if fr else None
        mx = (fr.max if fr and fr.max else self._max_freq)
        m["cpu_freq_ratio"] = (fr.current / mx) if fr and mx else None

        stats = psutil.cpu_stats()
        m["interrupts_per_s"] = max(stats.interrupts - self._ints, 0) / dt
        m["cpu_ctx_switches"] = max(stats.ctx_switches - self._ctx, 0) / dt
        self._ints = stats.interrupts
        self._ctx = stats.ctx_switches

        ct = psutil.cpu_times_percent(interval=None)
        m["dpc_pct"] = getattr(ct, "dpc", None) if IS_WIN else getattr(ct, "softirq", None)

        vm = psutil.virtual_memory()
        m["mem_percent"] = vm.percent
        m["mem_available_mb"] = vm.available / 2**20
        m["mem_active_mb"] = getattr(vm, "active", vm.used) / 2**20
        m["mem_rise_delta"] = max(0.0, vm.percent - self._prev_mem_pct)
        self._prev_mem_pct = vm.percent

        sw = psutil.swap_memory()
        m["swap_percent"] = sw.percent
        m["swap_io_pps"] = max((sw.sin - self._swap[0]) + (sw.sout - self._swap[1]), 0) / 4096 / dt
        self._swap = (sw.sin, sw.sout)

        pgmaj = _read_pgmajfault()
        if pgmaj is not None and self._pgmajfault is not None:
            m["pgmajfault_ps"] = max(pgmaj - self._pgmajfault, 0) / dt
        else:
            m["pgmajfault_ps"] = None
        if pgmaj is not None:
            self._pgmajfault = pgmaj

        m["cpu_temp"] = _safe(_cpu_temp)
        if m["cpu_temp"] is None:
            self._warn_sensor("cpu_temp", "CPU thermal sensor absent/blocked.", "Exposed via lm-sensors on Linux or ACPI/LibreHardwareMonitor on Windows.")
        else:
            self._clear_sensor("cpu_temp")

        m["fan_rpm"] = _safe(_fan_rpm)
        if m["fan_rpm"] is None:
            self._warn_sensor("fan_rpm", "Fan tachometer absent/blocked.", "Run LibreHardwareMonitor (Windows) or lm-sensors (Linux) if hardware exposes fan RPM.")
        else:
            self._clear_sensor("fan_rpm")

        m["vcore"] = _safe(_vcore)
        if m["vcore"] is None:
            self._warn_sensor("vcore", "Vcore sensor absent/blocked.", "Stored as None and masked out of TreeSHAP automatically.")
        else:
            self._clear_sensor("vcore")

        bat = _safe(psutil.sensors_battery) if hasattr(psutil, "sensors_battery") else None
        m["battery_percent"] = bat.percent if bat else None
        m["on_ac"] = bat.power_plugged if bat else None
        if bat is not None:
            m["low_batt_unplugged"] = 1.0 if (not bat.power_plugged and bat.percent <= 5.0) else 0.0
        else:
            m["low_batt_unplugged"] = None

        boot_time = _safe(psutil.boot_time, self._boot_time) or self._boot_time
        uptime_sec = max(0.0, time.time() - boot_time) if boot_time else None
        m["uptime_sec"] = uptime_sec
        m["reboot_flag"] = 1.0 if (boot_time and self._boot_time and abs(boot_time - self._boot_time) > 2.0) else 0.0
        m["recent_boot_flag"] = 1.0 if (uptime_sec is not None and uptime_sec < 300.0) else 0.0
        if boot_time:
            self._boot_time = boot_time

        d = psutil.disk_io_counters()
        if d and self._disk:
            rb, wb = max(0, d.read_bytes - self._disk.read_bytes), max(0, d.write_bytes - self._disk.write_bytes)
            ops = max(0, (d.read_count - self._disk.read_count) + (d.write_count - self._disk.write_count))
            busy_ms = max(0, (d.read_time - self._disk.read_time) + (d.write_time - self._disk.write_time))
            m["disk_read_mbps"], m["disk_write_mbps"] = rb / 2**20 / dt, wb / 2**20 / dt
            m["disk_latency_ms"] = busy_ms / ops if ops > 0 else 0.0
            m["disk_queue"] = busy_ms / (dt * 1000.0)
            if hasattr(d, "busy_time"):
                m["disk_util_pct"] = min(100.0, max(0, d.busy_time - self._disk.busy_time) / (dt * 10.0))
        self._disk = d

        smart = self._smart_attrs()
        m.update(smart)
        m.update(self._smart_deltas(smart))
        m["sys_errors"] = self._error_count()
        return {"rid": uuid.uuid4().hex, "ts_us": time.time_ns() // 1000, "metrics": m}
