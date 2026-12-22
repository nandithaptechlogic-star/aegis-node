"""AegisNode agent: sample -> persist/record -> auto-register -> forward."""
import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import sys
import threading
import time

if __package__ in (None, ""):
    _agent_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    if _agent_root not in sys.path:
        sys.path.insert(0, _agent_root)
    os.chdir(_agent_root)
    __package__ = "agent"

from . import config
from .buffer import Buffer
from .collector import Collector
from .uplink import Uplink

log = logging.getLogger("aegis.agent")


def _configure_agent_logging():
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    handlers: list[logging.Handler] = []
    if sys.stdout is not None:
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        handlers.append(sh)

    log_dir = os.getenv("AEGIS_AGENT_LOG_DIR", os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "logs")))
    try:
        os.makedirs(log_dir, exist_ok=True)
        fh = RotatingFileHandler(os.path.join(log_dir, "aegis_agent.log"), maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        handlers.append(fh)
    except Exception:
        pass
    root.handlers = handlers


def _append_jsonl(path: str, rec: dict, tag: str | None, node_id: str | None):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    row = {
        "rid": rec["rid"],
        "ts_us": rec["ts_us"],
        "node_id": node_id or "local-recorder",
        "workload_tag": tag or "untagged",
        "metrics": rec["metrics"],
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def run(argv=None, stop_event: threading.Event | None = None):
    parser = argparse.ArgumentParser(description="AegisNode Edge Telemetry Agent")
    parser.add_argument("--record", help="Optional JSONL path to passively record labeled samples")
    parser.add_argument("--tag", choices=["idle", "dev_build", "stress_test", "degrading"],
                        help="Workload tag for recorded JSONL runs")
    parser.add_argument("--offline-record-only", action="store_true",
                        help="Only record to --record JSONL without connecting to a server")
    parser.add_argument("--max-samples", type=int, default=0, help="Stop after N samples (0 = infinite)")
    args = parser.parse_args(argv)

    _configure_agent_logging()
    stopper = stop_event or threading.Event()
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, lambda *_: stopper.set())
            except Exception:
                pass

    cfg = config.load(require_auth=not args.offline_record_only)
    record_path = args.record or cfg.record_path
    workload_tag = args.tag or cfg.workload_tag

    col = Collector(cfg.smart_interval, cfg.error_scan_interval)
    buf = Buffer(cfg.buffer_path, cfg.buffer_max_rows) if not args.offline_record_only else None
    up = Uplink(cfg) if not args.offline_record_only else None

    if not args.offline_record_only and (not cfg.node_id or not cfg.api_key):
        backoff = 1.0
        while not stopper.is_set() and not up.register(col.capabilities()):
            log.info("Retrying auto-registration in %.1fs...", backoff)
            stopper.wait(backoff)
            backoff = min(backoff * 2, 30.0)
        if stopper.is_set():
            return
        saved_at = config.save(cfg)
        log.info("Saved auto-configured credentials to %s", saved_at)

    backoff, next_try, online = 1.0, 0.0, True
    nxt = time.monotonic()
    count = 0
    log.info("agent started node=%s backlog=%d record=%s tag=%s",
             cfg.node_id or "offline", buf.count() if buf else 0, record_path or "-", workload_tag or "-")

    while not stopper.is_set():
        sample = col.sample()
        if record_path:
            _append_jsonl(record_path, sample, workload_tag, cfg.node_id)

        if buf and up:
            buf.add(cfg.node_id, sample)          # always persist first (offline-first)
            if time.monotonic() >= next_try:
                for _ in range(cfg.max_batches_per_cycle):
                    if stopper.is_set():
                        break
                    batch = buf.peek(cfg.batch_size, cfg.node_id)
                    if not batch:
                        break
                    res = up.send(batch, diag=col.diagnostics())
                    if res == "retry":
                        if online:
                            log.warning("link down: buffering locally")
                        online, next_try = False, time.monotonic() + backoff
                        backoff = min(backoff * 2, 60.0)
                        break
                    buf.delete([r["rid"] for r in batch], cfg.node_id)
                    if not online:
                        log.info("link restored: draining backlog (%d left)", buf.count())
                    online, backoff = True, 1.0

        count += 1
        if args.max_samples and count >= args.max_samples:
            break
        nxt += cfg.sample_interval
        wait_s = max(0.0, nxt - time.monotonic())
        if stopper.wait(wait_s):
            break
        if nxt < time.monotonic() - cfg.sample_interval:
            nxt = time.monotonic()

    log.info("agent stopped cleanly")


if __name__ == "__main__":
    run()
