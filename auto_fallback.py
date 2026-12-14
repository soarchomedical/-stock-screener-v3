"""Active-webpage backup scanner for a missed GitHub schedule.

Only runs while at least one Streamlit browser session is alive. No Streamlit
commands are called from the worker thread. Never places securities orders.
"""
from __future__ import annotations
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, time
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo
from typing import Any

TZ = ZoneInfo("Asia/Shanghai")
LOCAL_REPORT = Path("/tmp/chaoge-tail-v20/latest.json")
# Deliberately spaced: a running scan is not preempted and cannot be duplicated.
SLOTS = [(time(14, 30), "14:30准备"), (time(14, 39), "14:39复核"),
         (time(14, 44), "14:44复核"), (time(14, 48), "14:48决策预检"),
         (time(14, 51), "14:51最终更新")]


def active_slot(now: datetime) -> str | None:
    if now.weekday() >= 5 or now.time() >= time(14, 53):
        return None
    eligible = [x[1] for x in SLOTS if now.time() >= x[0]]
    return f"{now.date()}:{eligible[-1]}" if eligible else None


def _run_backup(prior: dict | None) -> dict:
    import os, subprocess, sys
    from report_store import read, atomic_write, save_attempt
    from resident_scheduler import seconds_budget
    now=datetime.now(TZ)
    budget=seconds_budget(now)
    if budget<8: raise RuntimeError("距离14:53不足以完成可靠复核")
    if prior and prior.get("day")==now.date().isoformat():
        old=read(LOCAL_REPORT)
        if not old or old.get("day")!=prior.get("day") or str(old.get("quote_at") or "")<str(prior.get("quote_at") or ""):
            atomic_write(prior,LOCAL_REPORT)
    env={**os.environ,"TAIL_REPORT_DIR":str(LOCAL_REPORT.parent)}
    try:
        subprocess.run([sys.executable,str(Path(__file__).resolve().parent/"auto_runner.py")],env=env,timeout=budget,check=True)
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        doc={"version":"2.0","day":now.date().isoformat(),"run_at":now.isoformat(),"state":"timeout","quote_verified":False,"actionable":False,"errors":[type(exc).__name__],"lock_codes":[],"full_scores":[],"final_watch":[]}
        save_attempt(doc,LOCAL_REPORT)
        raise RuntimeError("网页备用扫描超时或失败，保留上次报告") from exc
    return read(LOCAL_REPORT)


class BackupScanner:
    def __init__(self):
        self.lock = Lock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tail-v20")
        self.future: Future | None = None
        self.last_slot: str | None = None
        self.report: dict | None = None
        self.error: str | None = None
        self.started_at: datetime | None = None

    def poll(self, now: datetime, remote_current: bool = False, prior: dict | None = None) -> dict[str, Any]:
        """Quick, non-blocking poll; schedules at most one concurrent scan."""
        with self.lock:
            if self.future and self.future.done():
                try:
                    self.report = self.future.result()
                    self.error = None
                except Exception as exc:
                    self.error = f"{type(exc).__name__}: {str(exc)[:110]}"
                self.future = None
            slot = active_slot(now)
            # If the independent report is fresh and already scored, skip a
            # duplicate request; the next slot can still trigger a new update.
            if slot and slot != self.last_slot and self.future is None:
                if not remote_current:
                    self.last_slot = slot
                    self.started_at = now
                    from report_store import read
                    saved = read(LOCAL_REPORT)
                    options = [x for x in (prior,self.report,saved) if x and x.get("day")==now.date().isoformat()]
                    prior = max(options, key=lambda x:(bool(x.get("lock_codes")), str(x.get("quote_at") or "")), default={})
                    self.future = self.pool.submit(_run_backup, prior)
            return {"running": self.future is not None,
                    "slot": self.last_slot, "report": self.report,
                    "error": self.error, "started_at": self.started_at}
