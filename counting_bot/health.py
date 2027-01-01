"""Structured, secret-free logs and a local heartbeat for deployment health checks."""
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path


class JsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname, "logger": record.name,
            "event": record.getMessage(),
        }
        payload.update(getattr(record, "fields", {}))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level):
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)


def log(logger, level, event, **fields):
    logger.log(level, event, extra={"fields": fields})


def write_health(path, **fields):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps({"timestamp": time.time(), **fields}) + "\n")
    os.replace(temp, path)


def healthy(path, max_age=90):
    try:
        data = json.loads(Path(path).read_text())
        age = time.time() - data["timestamp"]
        return data["ready"] is True and 0 <= age < max_age
    except (OSError, ValueError, KeyError, TypeError):
        return False


if __name__ == "__main__":
    raise SystemExit(0 if healthy(os.getenv("HEALTH_FILE", "health.json")) else 1)
