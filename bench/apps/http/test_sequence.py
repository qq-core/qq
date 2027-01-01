"""Concurrent counter histories for the deterministic HTTP client."""
import sys
import unittest
from unittest.mock import patch

import check
import sequence


def record(ticket, entry, begin, end, body, extra=b""):
    wire = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Length: %d\r\n%s\r\n" % (len(body), extra)) + body
    return f"{ticket} {entry} {begin} {end} {100 + begin} {100 + end} {len(wire)}\n".encode() + wire


class Sequence(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "linux", "needs the Linux HTTP runner")
    def test_connection_grid_and_descriptor_limit(self):
        import run

        pairs = len(check.workload("varied", 0))
        for width in (*run.CONNECTIONS, 1, 256):
            count = max(width, pairs)
            with self.subTest(width=width), patch.object(run.resource, "getrlimit") as limit:
                limit.return_value = width + 128, 65536
                sequence.check_batch_size(width, count, pairs)
                limit.return_value = width + 127, 65536
                with self.assertRaisesRegex(ValueError, "open file limit"):
                    sequence.check_batch_size(width, count, pairs)
        largest = max(run.CONNECTIONS)
        for width, count in ((largest + 1, largest + 1), (largest, largest - 1), (1, pairs - 1), (1, 1_000_001)):
            with self.subTest(width=width, count=count), self.assertRaisesRegex(ValueError, "batch size"):
                sequence.check_batch_size(width, count, pairs)

    def test_response_framing(self):
        task = (10, 11, 100)
        body = check.totals(10, 11, check.ACCOUNT_SEED + 100, check.REGION_SEED + 100)
        for field in (b"Content-Length: 0", b"content-type: text/plain",
                      b"Transfer-Encoding: chunked", b"Connection: close"):
            data = record(0, 0, 0, 1, body, field + b"\r\n")
            with self.subTest(field=field), self.assertRaises(ValueError):
                sequence.replay(data, [task], [1], 1, 1)

    def test_response_text(self):
        def reply(reason, server):
            return (b"HTTP/1.1 200 %s\r\nContent-Type: application/json\r\n"
                    b"Content-Length: 2\r\nServer: %s\r\n\r\n{}") % (reason, server)

        ok = b"OK\t\x80"
        self.assertEqual(sequence.response(reply(ok, ok)), b"{}")
        for bad in (b"OK\n", b"OK\r", b"OK\x00", b"OK\x7f"):
            for data in (reply(bad, ok), reply(ok, bad)):
                with self.subTest(data=data), self.assertRaises(ValueError):
                    sequence.response(data)

    def test_precedence_crosses_counter_orders(self):
        # X finishes before Z starts. Both individual counter orders fit.
        # But X,Z,Y on account and Y,X,Z on region would force Z's account
        # increment before Y's two increments and hence before X's reply.
        with self.assertRaisesRegex(ValueError, "account-first"):
            sequence.account_first([(0, 3, 1, 2), (1, 8, 3, 1), (5, 9, 2, 3)])

    def test_rotation_and_overlapping_replies(self):
        tasks = [(10, 11, 100), (12, 13, 200)]

        def body(i, a, r, extra=0):
            account, region, units = tasks[i]
            return check.totals(account, region, check.ACCOUNT_SEED + units * a + extra, check.REGION_SEED + units * r)

        # Connection zero wraps to the second pair while connection one is
        # waiting for its reply. Their two updates may have opposite ranks.
        first = record(0, 0, 0, 2, body(0, 1, 1))
        next_reply = record(2, 1, 3, 4, body(1, 2, 1))
        last = record(1, 1, 1, 5, body(1, 1, 2))
        batch = first + next_reply + last

        def check_batch(data, hits):
            return sequence.replay(data, tasks, hits, 2, 3)

        expected = sum(len(body(*r)) for r in [(0, 1, 1), (1, 2, 1), (1, 1, 2)])
        self.assertEqual(check_batch(batch, [1, 2]), (expected, 1))
        # Same sockets and inputs, but the second pair's first reply
        # arrives before the other socket starts its next request.
        serial = (record(1, 1, 1, 2, body(1, 1, 1)) + record(0, 0, 0, 3, body(0, 1, 1))
                  + record(2, 1, 4, 5, body(1, 2, 2)))
        self.assertEqual(check_batch(serial, [1, 2]), (expected, 0))
        with self.assertRaisesRegex(ValueError, "final probes"):
            check_batch(batch, [2, 1])
        cases = {
            "connection": first + record(1, 1, 3, 4, body(1, 2, 1)) + last,
            "rotation": first + record(2, 0, 3, 4, body(1, 2, 1)) + last,
            "duplicate rank": first + record(2, 1, 3, 4, body(1, 1, 1)) + last,
            "wrong pair": first + record(2, 1, 3, 4, body(0, 2, 1)) + last,
            "off by one": first + record(2, 1, 3, 4, body(1, 2, 1, extra=1)) + last,
            "late timestamp": batch.replace(b" 102 ", b" 108 ", 1),
            "partial": batch[:-1],
            "extra": batch + first,
        }
        for name, data in cases.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                check_batch(data, [1, 2])
