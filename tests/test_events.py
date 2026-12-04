"""What changed, for the event streams: revisions per topic, waits that wake on a change, and the cap on streams."""

import threading
import unittest
from unittest.mock import patch

from deck import events


class EventsTest(unittest.TestCase):
    def setUp(self):
        # The revisions and the stream count are the process's own; each test starts from none.
        for kept in (events.REVS, events.STATE):
            patcher = patch.dict(kept)
            patcher.start()
            self.addCleanup(patcher.stop)
        events.REVS.clear()
        events.STATE.update(streams=0, closed=False)

    def test_a_bump_wakes_a_waiting_stream_with_the_topics_it_has_not_seen(self):
        seen = events.revisions()
        self.assertEqual(events.wait(seen, timeout=0.01), {})  # nothing changed: the wait times out empty
        woke = []
        waiting = threading.Thread(target=lambda: woke.append(events.wait(seen, timeout=10)))
        waiting.start()
        events.bump("tasks")
        waiting.join(10)
        self.assertEqual(woke, [{"tasks": 1}])
        events.bump("tasks")
        events.bump("limits")
        self.assertEqual(events.revisions(), {"tasks": 2, "limits": 1})
        self.assertEqual(events.wait({"tasks": 1}, timeout=0), {"tasks": 2, "limits": 1})
        self.assertEqual(events.wait(events.revisions(), timeout=0), {})

    def test_streams_are_capped_and_all_end_when_the_deck_closes(self):
        self.assertEqual([events.join() for _ in range(events.MAX_STREAMS + 1)], [True] * events.MAX_STREAMS + [False])
        self.assertEqual(events.streams(), events.MAX_STREAMS)
        events.leave()
        self.assertTrue(events.join())  # a place that was left is taken again
        for _ in range(events.MAX_STREAMS + 2):
            events.leave()
        self.assertEqual(events.streams(), 0)  # never below none
        ended = []
        waiting = threading.Thread(target=lambda: ended.append(events.wait(events.revisions(), timeout=10)))
        waiting.start()
        events.close()
        waiting.join(10)
        self.assertEqual(ended, [None])
        self.assertFalse(events.join())  # a closing deck takes no new stream
        events.reopen()
        self.assertTrue(events.join())
