"""One combined, human-readable log file: logs/bot.log (Session 9).

Everything the app and the web server say lands in one place, in plain
lines like:

    2026-07-21 14:03:22 INFO  app.handlers.router: +919812345678 @ Mehra Eye
    Clinic: main_menu -> booking_pick_slot

Why: during a live pilot the question is always "what did the bot just do
and why" — chasing that across uvicorn.out.log / uvicorn.err.log / the
console is what this file removes. Those other logs still exist (whatever
starts uvicorn owns them); bot.log is the one you tail.

Privacy rule carried over from Session 3: message BODIES never appear in
logs — only ids, states, routes, and intent labels. Bodies that need review
go to the unmatched_messages table, which has a retention story.
"""
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path("logs")
LOG_FILE = LOG_DIR / "bot.log"
_HANDLER_NAME = "clinic-bot-combined-file"

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# Uvicorn configures "uvicorn" and "uvicorn.access" with propagate=False, so
# the root handler never sees them — attach the file handler directly to get
# server lines (startup, requests, tracebacks) into the same file.
# ("uvicorn.error" is NOT listed: it propagates to "uvicorn", so listing it
# too would write those lines twice.)
_EXTRA_LOGGERS = ("uvicorn", "uvicorn.access")


def setup_logging(level: int = logging.INFO) -> None:
    """Configure console + combined-file logging. Safe to call twice."""
    root = logging.getLogger()
    if any(h.name == _HANDLER_NAME for h in root.handlers):
        return  # already configured (uvicorn --reload re-imports the app)

    LOG_DIR.mkdir(exist_ok=True)
    formatter = logging.Formatter(_FORMAT, datefmt=_DATE_FORMAT)

    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.name = _HANDLER_NAME
    file_handler.setFormatter(formatter)

    console = logging.StreamHandler()
    console.setFormatter(formatter)

    root.setLevel(level)
    root.addHandler(file_handler)
    root.addHandler(console)

    for name in _EXTRA_LOGGERS:
        extra = logging.getLogger(name)
        if not any(h.name == _HANDLER_NAME for h in extra.handlers):
            extra.addHandler(file_handler)

    # Two "ran the poller" lines a minute would drown the file; the reminder
    # engine already logs every actual send/failure itself.
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
