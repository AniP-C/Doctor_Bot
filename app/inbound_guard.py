"""Should we act on this inbound message at all?

Two ways a provider hands us a message the patient is no longer waiting on,
both observed live on 2026-07-24:

1. **Backlog replay.** While our endpoint was unreachable (server down, or a
   stale ngrok URL after a restart), Meta could not deliver its webhooks — so
   it queued them and retried. The moment the endpoint came back, the whole
   backlog arrived in a one-second burst and the bot answered every one of
   them. To the patient that reads as the bot spontaneously messaging them
   minutes or hours later, out of nowhere. The `age` check below drops those:
   past a few minutes, a menu reply is noise, not service.

2. **Redelivery of the same message.** Meta retries any delivery it doesn't
   see acknowledged quickly, and explicitly documents that a message id can
   arrive more than once. Without the `seen` check the patient gets the same
   reply two or three times.

Both checks are deliberately at the transport edge (the webhook), not in the
router: they are about how the message *arrived*, not what it says. Handlers
and tests that call handle_message() directly are unaffected.

ADR: process-local, no database. Same reasoning as the conversation store —
single uvicorn worker, and this is throwaway delivery bookkeeping, not patient
data. Note the dedup set is empty right after a restart *by design*: the
backlog burst that follows a restart is exactly what the age check handles,
and those messages all carry distinct ids anyway, so persisting ids would not
have stopped them.
"""
import logging
import threading
from collections import OrderedDict
from datetime import datetime

from app.channels.base import InboundMessage
from app.config import settings
from app.timeutil import utcnow

logger = logging.getLogger(__name__)


class SeenMessages:
    """Bounded, thread-safe set of recently-processed message ids.

    Bounded because the process is long-lived and ids are never reused: an
    unbounded set is a slow memory leak. Oldest ids are evicted first — a
    provider retry always follows closely behind the original, so the window
    only has to outlive the retry, not the day.

    Thread-safe because uvicorn serves requests on a thread pool: two webhook
    deliveries of the same message can genuinely land at once, and a plain set
    would let both through.
    """

    def __init__(self, max_size: int = 2000):
        self._max_size = max_size
        self._ids: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()

    def add_if_new(self, message_id: str) -> bool:
        """True if this id is new (and records it); False if already seen.

        Empty ids are always "new" — an id-less message can't be deduped, and
        silently dropping every one of them would be worse than a rare repeat.
        """
        if not message_id:
            return True
        with self._lock:
            if message_id in self._ids:
                return False
            self._ids[message_id] = None
            while len(self._ids) > self._max_size:
                self._ids.popitem(last=False)
            return True

    def __len__(self) -> int:
        with self._lock:
            return len(self._ids)


_seen = SeenMessages()


def reset_seen() -> None:
    """Drop the dedup window (tests; also lets an operator clear it if ever
    needed). Not called in normal operation."""
    global _seen
    _seen = SeenMessages()


def _age_seconds(sent_at: datetime | None, now: datetime) -> float | None:
    if sent_at is None:
        return None
    return (now - sent_at).total_seconds()


def skip_reason(msg: InboundMessage, *, now: datetime | None = None) -> str | None:
    """None to process this message, else a short reason to log and drop it.

    Order matters: the staleness check runs FIRST so a stale message never
    consumes a slot in the dedup window.
    """
    now = now or utcnow()

    max_age = settings.inbound_max_age_minutes * 60
    if max_age > 0:
        age = _age_seconds(msg.sent_at, now)
        # A clock skew between Meta and this machine can make `age` negative
        # (message "from the future"); that's not stale, so only compare above.
        if age is not None and age > max_age:
            return f"stale ({int(age)}s old, limit {int(max_age)}s)"

    if not _seen.add_if_new(msg.message_id):
        return "duplicate (already processed)"

    return None


def should_process(msg: InboundMessage, *, now: datetime | None = None) -> bool:
    """Convenience wrapper that logs the drop. The webhook uses this."""
    reason = skip_reason(msg, now=now)
    if reason is None:
        return True
    # Ids only, no body — same discipline as every other inbound log line.
    logger.info("Skipping inbound %s from %s: %s", msg.message_id, msg.sender, reason)
    return False
