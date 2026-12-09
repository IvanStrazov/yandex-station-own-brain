"""Учёт расхода по клиентам — простой JSONL-лог (без секретов)."""
import json
import threading
import time

from . import config

_lock = threading.Lock()


def log(client: str, meta: dict, dt_s: float) -> None:
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "client": client,
        "searched": meta.get("searched"),
        "query": meta.get("search_query"),
        "events": meta.get("events_called"),
        "events_args": meta.get("events_args"),
        "memory_used": meta.get("memory_used"),
        "remembered": meta.get("remembered"),
        "forgot": meta.get("forgot"),
        "dt_s": round(dt_s, 2),
        "usage": meta.get("usage") or {},
        "error": meta.get("error"),
    }
    try:
        with _lock, open(config.USAGE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
