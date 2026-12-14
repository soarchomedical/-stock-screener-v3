"""Atomic JSON reports; public reports contain research only, never personal positions."""
from pathlib import Path
from datetime import datetime
from uuid import uuid4
import json
import os

def atomic_write(doc, path):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

def read(path):
    try:
        doc=json.loads(Path(path).read_text(encoding="utf-8"))
        return doc if isinstance(doc,dict) else {}
    except (OSError, ValueError):
        return {}

def save_attempt(doc, latest):
    latest=Path(latest)
    now=datetime.fromisoformat(doc["run_at"])
    day=now.date().isoformat()
    dest=latest.parent / "history" / day / (now.strftime("%H%M%S")+"_"+uuid4().hex[:8]+".json")
    atomic_write(doc, dest)
    atomic_write(doc, latest.parent / "last_attempt.json")
    old=read(latest)
    if doc.get("state")=="outside_window":
        if not old: atomic_write(doc,latest)
        return
    same=old.get("day")==doc.get("day")
    bad=doc.get("state") in {"unverified","stale","error","no_verified_candidates","timeout"}
    if same and old.get("quote_verified") and (bad or str(old.get("quote_at") or "")>str(doc.get("quote_at") or "")):
        return
    if same and old.get("lock_codes") and not doc.get("lock_codes"):
        return
    atomic_write(doc,latest)
