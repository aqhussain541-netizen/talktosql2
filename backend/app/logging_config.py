import logging
import json
import sys
import time


class JsonFormatter(logging.Formatter):
    """
    One JSON object per line to stdout. This is the format systemd's journal,
    Docker's log driver, and basically every log aggregator (Loki, CloudWatch,
    Datadog) expects out of the box — no extra shipping config needed.
    """
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Attach any extra fields passed via logger.info("...", extra={...})
        for key, value in record.__dict__.items():
            if key in ("args", "msg", "levelname", "levelno", "pathname", "filename",
                       "module", "exc_info", "exc_text", "stack_info", "lineno",
                       "funcName", "created", "msecs", "relativeCreated", "thread",
                       "threadName", "processName", "process", "name", "message"):
                continue
            payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO"):
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    # Quiet down noisy third-party loggers unless something's actually wrong
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    return root


logger = logging.getLogger("textsql")
