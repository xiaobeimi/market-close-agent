"""Workbench logging via stdlib ``logging.handlers.RotatingFileHandler``.

All application logs (root logger, so every module's ``getLogger``) go to
``<state_dir>/logs/workbench.log``.  The handler itself rotates: when the
file would exceed ``MAX_BYTES`` it renames the current file to ``.1``
(older archives shift to ``.2`` ... ``.4``, the oldest is deleted) and
opens a fresh current file -- no copytruncate, no lost/duplicated lines
around rotation.

launchd's StandardOutPath/StandardErrorPath point at a separate fallback
file (``workbench.launchd.log``) that only receives shell/uv output from
before Python logging is configured; application output never goes there.
When run interactively in a terminal, logs are mirrored to stderr too.
"""

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType

MAX_BYTES = 256 * 1024 * 1024  # 256 MB per file
BACKUP_COUNT = 4  # current + .1-.4 = 5 files total
LOG_FILENAME = "workbench.log"
FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def setup_workbench_logging(state_dir: Path,
                            max_bytes: int = MAX_BYTES,
                            backup_count: int = BACKUP_COUNT,
                            ) -> RotatingFileHandler:
    """Route the root logger to a rotating file under ``state_dir/logs``.

    Replaces any handlers installed earlier (e.g. cli.basicConfig) so
    application logs are written once, to the rotating file.  Unhandled
    exceptions in the main and worker threads are logged with tracebacks.
    Returns the file handler (mainly for tests).
    """
    log_dir = Path(state_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_dir / LOG_FILENAME, maxBytes=max_bytes,
        backupCount=backup_count, encoding="utf-8")
    handler.setFormatter(logging.Formatter(FORMAT))

    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
        old.close()
    root.addHandler(handler)
    if sys.stderr.isatty():  # manual terminal run: mirror to console
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter(FORMAT))
        root.addHandler(console)
    root.setLevel(logging.INFO)

    def _excepthook(exc_type: type[BaseException],
                    exc: BaseException,
                    tb: TracebackType | None) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        logging.getLogger("workbench").error(
            "unhandled exception", exc_info=(exc_type, exc, tb))

    sys.excepthook = _excepthook

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        logging.getLogger("workbench").error(
            "unhandled exception in thread %s",
            args.thread.name if args.thread else "?",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    threading.excepthook = _thread_excepthook
    return handler
