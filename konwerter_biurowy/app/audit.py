"""Dziennik zdarzen (kto, kiedy, co) - bez tresci przetwarzanych danych."""
from __future__ import annotations

import json
import logging
import logging.handlers
from datetime import datetime
from pathlib import Path

_logger = logging.getLogger("konwerter.audit")


def setup(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    if _logger.handlers:
        return
    h = logging.handlers.TimedRotatingFileHandler(log_dir / "dziennik.jsonl", when="midnight",
                                                  backupCount=400, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(h)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False


def log(event: str, user: str | None = None, **data) -> None:
    rec = {"czas": datetime.now().isoformat(timespec="seconds"), "zdarzenie": event, "uzytkownik": user}
    rec.update(data)
    _logger.info(json.dumps(rec, ensure_ascii=False, default=str))


def read_recent(log_dir: Path, limit: int = 300) -> list[dict]:
    path = log_dir / "dziennik.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out
