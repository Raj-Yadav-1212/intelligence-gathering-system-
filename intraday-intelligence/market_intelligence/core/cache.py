"""
market_intelligence/core/cache.py

Report cache — persists completed reports to disk (JSON).
Windows-compatible: uses a simple .lock file with retry instead of fcntl.

Storage layout:
  cache/
    reports/
      YYYYMMDD_HHMMSS_<hash>.json
      index.json
"""

import hashlib
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

_BASE        = Path(__file__).parent.parent / "cache"
_REPORTS_DIR = _BASE / "reports"
_INDEX_FILE  = _BASE / "index.json"
_LOCK_FILE   = _BASE / ".lock"

_REPORTS_DIR.mkdir(parents=True, exist_ok=True)


# ── Cross-platform file lock ─────────────────────────────────────

class _FileLock:
    """Simple cross-platform lock using an exclusive lock file."""

    def __init__(self, path: Path, timeout: float = 10.0):
        self.path    = path
        self.timeout = timeout
        self._handle = None

    def acquire(self):
        deadline = time.time() + self.timeout
        while True:
            try:
                # O_CREAT | O_EXCL = fail if file already exists → atomic lock
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.close(fd)
                return
            except FileExistsError:
                if time.time() > deadline:
                    # Stale lock (process crashed) — remove and retry once
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                time.sleep(0.05)

    def release(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_):
        self.release()


# ── Helpers ──────────────────────────────────────────────────────

def _safe_json(obj):
    if isinstance(obj, datetime):
        return obj.isoformat()
    raise TypeError(f"Not serialisable: {type(obj)}")


def _report_id(tickers: list) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    h  = hashlib.md5("".join(sorted(tickers)).encode()).hexdigest()[:6]
    return f"{ts}_{h}"


def _load_index() -> list:
    if not _INDEX_FILE.exists():
        return []
    try:
        return json.loads(_INDEX_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _save_index(index: list):
    _INDEX_FILE.write_text(
        json.dumps(index, indent=2, default=_safe_json),
        encoding="utf-8",
    )


# ── Public API ───────────────────────────────────────────────────

def save_report(report: dict, tickers: list) -> str:
    rid  = _report_id(tickers)
    path = _REPORTS_DIR / f"{rid}.json"

    with _FileLock(_LOCK_FILE):
        path.write_text(
            json.dumps(report, indent=2, default=_safe_json),
            encoding="utf-8",
        )
        index = _load_index()
        index.insert(0, {
            "id":           rid,
            "tickers":      tickers,
            "generated_at": report.get("generated_at", ""),
            "signal":       report.get("market_overview", {}).get("signal", ""),
            "news_count":   report.get("market_overview", {}).get("total_news_items", 0),
            "path":         str(path),
        })
        _save_index(index[:50])

    log.info(f"[Cache] saved: {rid}")
    return rid


def load_report(report_id: str) -> Optional[dict]:
    path = _REPORTS_DIR / f"{report_id}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        log.error(f"[Cache] load {report_id}: {e}")
        return None


def list_reports(limit: int = 20) -> list:
    return _load_index()[:limit]


def delete_report(report_id: str) -> bool:
    path = _REPORTS_DIR / f"{report_id}.json"
    with _FileLock(_LOCK_FILE):
        path.unlink(missing_ok=True)
        _save_index([r for r in _load_index() if r["id"] != report_id])
    log.info(f"[Cache] deleted: {report_id}")
    return True


def clear_all_reports():
    with _FileLock(_LOCK_FILE):
        for f in _REPORTS_DIR.glob("*.json"):
            f.unlink(missing_ok=True)
        _save_index([])
    log.info("[Cache] all reports cleared")


def get_cache_stats() -> dict:
    files = list(_REPORTS_DIR.glob("*.json"))
    total = sum(f.stat().st_size for f in files)
    return {
        "report_count":  len(files),
        "total_size_kb": round(total / 1024, 1),
        "reports_dir":   str(_REPORTS_DIR),
    }
