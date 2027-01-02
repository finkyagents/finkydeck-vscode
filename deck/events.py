"""What changed, for GET /api/events: a revision counter per topic, and a Condition the streams wait on.

Topics: `tasks` (any task saved), `status` (the loop's session listing, pause, loop error), `limits`
(a Claude or Codex usage reading), `boards` (the projects' issue repositories, whose boards the deck
lists) and, from the board sync and a change of the board's saved views, `board:<owner>/<n>`. An event carries
only the topic's new revision; a client that hears one reads what the topic covers again: /api/state, or for a board
/api/board and /api/board/views. Nothing here takes
tasks.LOCK, so a stream never waits on a tick and a tick never waits on a stream.
"""
import threading

PING = 15  # seconds between `: ping` comments on a quiet stream
MAX_STREAMS = 8  # open streams at once; one per VS Code window is the normal case

CHANGED = threading.Condition()
REVS = {}  # topic -> revision
STATE = {"streams": 0, "closed": False}


def bump(topic):
    """Record that `topic` changed and wake every stream."""
    with CHANGED:
        REVS[topic] = REVS.get(topic, 0) + 1
        CHANGED.notify_all()


def revisions():
    with CHANGED:
        return dict(REVS)


def wait(seen, timeout=None):
    """The topics whose revision is not the one in `seen`, once there are any or `timeout` seconds pass
    (then {}). None once the deck is closing."""
    timeout = PING if timeout is None else timeout
    with CHANGED:
        CHANGED.wait_for(lambda: STATE["closed"] or any(seen.get(topic) != rev for topic, rev in REVS.items()), timeout)
        if STATE["closed"]:
            return None
        return {topic: rev for topic, rev in REVS.items() if seen.get(topic) != rev}


def join():
    """Take one of the MAX_STREAMS places. False when they are all taken or the deck is closing."""
    with CHANGED:
        if STATE["closed"] or STATE["streams"] >= MAX_STREAMS:
            return False
        STATE["streams"] += 1
        return True


def leave():
    with CHANGED:
        STATE["streams"] = max(0, STATE["streams"] - 1)


def streams():
    """How many streams are open: while any is, the usage limits are read more often."""
    with CHANGED:
        return STATE["streams"]


def close():
    """End every stream: the deck is stopping."""
    with CHANGED:
        STATE["closed"] = True
        CHANGED.notify_all()


def reopen():
    """A deck that serves takes streams again (serve() in tests runs more than once per process)."""
    with CHANGED:
        STATE["closed"] = False
