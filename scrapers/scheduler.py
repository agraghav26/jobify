"""Foreground automation worker and operator CLI."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal

from core.config import get_settings
from core.db import get_connection, init_db
from core.logger import configure_from_settings
from core.scheduling import automation_summary, get_schedule, update_schedule
from core.scheduling_worker import SchedulingWorker, run_until_request_terminal
from core.scrape_queue import cancel_request, enqueue_scrape_request, retry_request


def _print(value) -> None:
    print(json.dumps(value, indent=2, sort_keys=True, default=str))


async def _worker(settings) -> int:
    worker = SchedulingWorker(db_path=settings.db_path, settings=settings)
    await worker.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        signum = getattr(signal, name, None)
        if signum is not None:
            try:
                loop.add_signal_handler(signum, stop.set)
            except NotImplementedError:
                pass
    try:
        await stop.wait()
    finally:
        await worker.stop()
    return 0


async def _wait(settings, request_id: str) -> dict:
    worker = SchedulingWorker(db_path=settings.db_path, settings=settings)
    await worker.start()
    try:
        return await run_until_request_terminal(worker, request_id)
    finally:
        await worker.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Jobify durable automation operator")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("worker")
    commands.add_parser("status")
    enable = commands.add_parser("enable")
    enable.add_argument("--interval-minutes", type=int, default=240)
    enable.add_argument("--timezone", default="Asia/Kolkata")
    commands.add_parser("disable")
    run_now = commands.add_parser("run-now")
    run_now.add_argument("--wait", action="store_true")
    cancel = commands.add_parser("cancel")
    cancel.add_argument("request_id")
    retry = commands.add_parser("retry")
    retry.add_argument("request_id")
    retry.add_argument("--wait", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    configure_from_settings(settings)
    init_db(settings.db_path, backup_dir=settings.backup_dir)
    if args.command == "worker":
        return asyncio.run(_worker(settings))

    conn = get_connection(settings.db_path)
    try:
        if args.command == "status":
            _print(automation_summary(conn))
            return 0
        if args.command == "enable":
            current = get_schedule(conn)
            _print(update_schedule(
                conn, revision=current["revision"], enabled=True,
                interval_minutes=args.interval_minutes, timezone_name=args.timezone,
            ))
            return 0
        if args.command == "disable":
            current = get_schedule(conn)
            _print(update_schedule(conn, revision=current["revision"], enabled=False))
            return 0
        if args.command == "run-now":
            result = enqueue_scrape_request(conn, trigger="run_now")
            request_id = result.request["id"]
            _print(result.request)
            wait = args.wait
        elif args.command == "cancel":
            _print(cancel_request(conn, args.request_id))
            return 0
        else:
            result = retry_request(conn, args.request_id)
            request_id = result.request["id"]
            _print(result.request)
            wait = args.wait
    finally:
        conn.close()
    if wait:
        request = asyncio.run(_wait(settings, request_id))
        _print(request)
        return 0 if request["status"] == "succeeded" else (2 if request["status"] == "partial" else 1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
