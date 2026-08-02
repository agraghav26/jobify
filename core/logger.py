"""Explicit Jobify logging configuration.

Importing a module never creates a log file.  Entrypoints first load ``Settings``
and then call :func:`configure_logging`, which keeps tests and library imports
free of writes to the project log directory.
"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path


_CONFIGURED = False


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
