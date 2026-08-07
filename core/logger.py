"""Explicit Jobify logging configuration.

Importing a module never creates a log file.  Entrypoints first load ``Settings``
and then call :func:`configure_logging`, which keeps tests and library imports
free of writes to the project log directory.
"""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path


_CONFIGURED = False
_SECRET_PATTERNS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+"),
    re.compile(r"(?i)((?:pairing[_ -]?code|credential|access[_ -]?token)\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"https://api\.telegram\.org/bot[^/\s]+", re.IGNORECASE),
)


def redact_log_text(value: object) -> str:
    """Remove known credential shapes without attempting to log private payloads."""
    text = str(value)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda match: f"{match.group(1)}[REDACTED]" if match.lastindex else "https://api.telegram.org/bot[REDACTED]", text)
    return text


class _SecretRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        rendered = record.getMessage()
        redacted = redact_log_text(rendered)
        if redacted != rendered:
            record.msg = redacted
            record.args = ()
        return True


def configure_logging(
    *,
    level: str = "INFO",
    log_path: str | Path | None = None,
    enable_file: bool = True,
    force: bool = False,
) -> None:
    global _CONFIGURED
    if _CONFIGURED and not force:
        return

    root = logging.getLogger("jobify")
    if force:
        for handler in list(root.handlers):
            handler.close()
            root.removeHandler(handler)

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root.setLevel(numeric_level)
    root.propagate = True

    console = logging.StreamHandler()
    console.setLevel(numeric_level)
    console.addFilter(_SecretRedactionFilter())
    console.setFormatter(logging.Formatter(
        "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s", datefmt="%H:%M:%S"
    ))
    root.addHandler(console)

    if enable_file and log_path:
        path = Path(log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setLevel(numeric_level)
        file_handler.addFilter(_SecretRedactionFilter())
        file_handler.setFormatter(logging.Formatter(
            "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))
        root.addHandler(file_handler)
    _CONFIGURED = True


def configure_from_settings(settings, *, enable_file: bool | None = None) -> None:
    if enable_file is None:
        enable_file = "PYTEST_CURRENT_TEST" not in os.environ
    configure_logging(
        level=settings.log_level,
        log_path=settings.log_path,
        enable_file=enable_file,
    )


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(f"jobify.{name}")
    if not logger.handlers:
        logger.addHandler(logging.NullHandler())
    return logger
