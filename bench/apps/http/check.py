"""The same wire and state checks for every qq-http implementation."""

from array import array
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from heapq import merge
from http.client import HTTPConnection, parse_headers
from itertools import chain, repeat
import json
import re
from socket import SHUT_WR, create_connection
import threading
from typing import NamedTuple

HEADERS = {"Content-Type": "application/json"}
PROFILES = ("hot", "spread", "varied")


def require(condition, data):
    if not condition:
        raise ValueError(data)


def is_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def encode(**fields):
    return json.dumps(fields, separators=(",", ":")).encode("ascii")


def usage(account, region, units):
    return encode(account=account, region=region, units=units)


def totals(account, region, local, area):
    return encode(account=account, region=region, account_units=local, region_units=area)


def connection(port):
    return HTTPConnection("127.0.0.1", port, timeout=10)


def send(conn, body, status=200, method="POST", path="/usage", split=False):
    if split:
        conn.putrequest(method, path)
        conn.putheader("Content-Type", HEADERS["Content-Type"])
        conn.putheader("Content-Length", len(body))
        conn.endheaders(body[:7])
        conn.send(body[7:])
    else:
        conn.request(method, path, body, HEADERS)
    reply = conn.getresponse()
    data = reply.read()
    require(reply.version == 11 and reply.status == status, (method, path, body, reply.status, data))
    require(reply.getheader("Content-Type") == "application/json", reply.getheaders())
    require(reply.getheader("Content-Length") == str(len(data)), reply.getheaders())
    require(not reply.will_close, "server closed a keep-alive connection")
    return data


def read_json(reader, status, expected):
    line = reader.readline(1024)
    require(line.split(maxsplit=2)[:2] == [b"HTTP/1.1", str(status).encode("ascii")], line)
    headers = parse_headers(reader)
    require(headers.get("Content-Type") == "application/json", headers.items())
    require(headers.get("Content-Length") == str(len(expected)), headers.items())
    actual = reader.read(len(expected))
    require(actual == expected, (actual, expected))
    return actual


def check_pipeline(port, digest):
    """Send several requests before reading replies and reuse the same socket."""
    a, r = 2, 3
    # Two full-size JSON bodies force the pipeline across a 2 KiB read boundary.
    batch = ((usage(a, r, 5).ljust(1024), 200, totals(a, r, 5, 5)),
             (usage(a, r, 0), 400, b"{}"),
             (usage(a, r, 17).ljust(1024), 200, totals(a, r, 22, 22)))
    followup = (usage(a, r, 1), 200, totals(a, r, 23, 23))

    def request(body):
        head = (f"POST /usage HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n")
        return head.encode("ascii") + body

    with create_connection(("127.0.0.1", port), timeout=10) as conn, conn.makefile("rb") as reader:
        for group in (batch, (followup,)):
            conn.sendall(b"".join(request(body) for body, _, _ in group))
            for _, status, expected in group:
                actual = read_json(reader, status, expected)
                digest.update(actual + b"\n")
        # The next client batch checks both counters still start at zero.
        conn.sendall(request(usage(7, 9, 3).ljust(1025)))
        line = reader.readline(1024)
        require(line.startswith((b"HTTP/1.1 400 ", b"HTTP/1.1 413 ")), ("body limit", line))


def check_head(port):
    """Check HEAD rejections before and after the request body limit."""
    host = "127.0.0.1"
    prefix = f" /usage HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: "
    closing = f"{prefix}close\r\n\r\n"
    keep = f"{prefix}keep-alive\r\n\r\n"

    def check(last, expected, *, heads=0, late=""):
        requests = f"HEAD{keep}" * heads + last
        with create_connection((host, port), timeout=10) as conn, conn.makefile("rb") as reader:
            conn.sendall(requests.encode("ascii"))
            for i in range(heads + 1):
                state = "close" if i == heads else "keep-alive"
                line = reader.readline(1024)
                require(line.startswith(b"HTTP/1.1 400 "), ("rejection status", line))
                headers = parse_headers(reader)
                require(headers.get("Content-Type") == "application/json", headers.items())
                require(headers.get("Content-Length") == "2", headers.items())
                require(headers.get("Connection") == state, (state, headers.items()))
            actual = reader.read(3)
            require(actual == expected, ("rejection payload", actual, expected))
            if late:
                # EOF on the response must leave the upload side open for a delayed body.
                conn.sendall(late[:1].encode("ascii"))
                conn.sendall(late[1:].encode("ascii"))
                conn.shutdown(SHUT_WR)

    check(f"HEAD{closing}", b"")
    check(f"GET{closing}", b"{}", heads=1)
    data = " " * 1025
    bodies = ((f"Content-Length: {len(data)}\r\n\r\n", data),
              (f"Transfer-Encoding: chunked\r\n\r\n{len(data):x}\r\n", f"{data}\r\n0\r\n\r\n"))
    for header, body in bodies:
        limit = f"{prefix}keep-alive\r\n{header}"
        check(f"HEAD{limit}{body}", b"")
        check(f"POST{limit}{body}", b"{}", heads=1)
        # Cross a worker turn with either a partially buffered body or a wholly delayed upload.
        check(f"POST{limit}{body}", b"{}", heads=17)
        check(f"HEAD{limit}", b"", heads=17, late=body)
        check(f"POST{limit}", b"{}", heads=17, late=body)


def check_progress(port):
    """Hold one body open until another connection has received its response."""
    address = ("127.0.0.1", port)
    post = b"POST /usage HTTP/1.1\r\nHost: localhost\r\nExpect: 100-continue\r\n"
    get = b"GET /usage HTTP/1.1\r\nHost: localhost\r\n\r\n"
    with (closing(connection(port)) as peer, create_connection(address, timeout=10) as conn,
          conn.makefile("rb") as reader):
        for key, chunked in ((4, False), (5, True)):
            require(send(peer, usage(key, key, 1)) == totals(key, key, 1, 1), "initial totals")
            body = usage(key, key, 4)
            if chunked:
                header = b"Transfer-Encoding: chunked\r\n\r\n"
                body = f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n"
            else:
                header = f"Content-Length: {len(body)}\r\n\r\n".encode()
            # Put a request beyond the server's first turn in the same read buffer.
            count = 17 if chunked else 0
            conn.sendall(get * count + post + header)
            for _ in range(count):
                read_json(reader, 400, b"{}")
            line = reader.readline(1024)
            require(line == b"HTTP/1.1 100 Continue\r\n", line)
            parse_headers(reader)
            conn.sendall(body[:7])
            require(send(peer, usage(key, key, 2)) == totals(key, key, 3, 3), "peer totals")
            conn.sendall(body[7:])
            read_json(reader, 200, totals(key, key, 7, 7))


def contract(port, *, qq_checks=False):
    """Compare both counters byte for byte and check atomicity across clients."""
    digest = sha256()
    conn = connection(port)

    def check(expected, *args, **kw):
        actual = send(conn, *args, **kw)
        require(actual == expected, (actual, expected))
        digest.update(actual + b"\n")

    first = usage(1, 64, 7)
    try:
        check(totals(1, 64, 7, 7), first, split=True)
        check(b"{}", first, 400, method="PUT")
        check(b"{}", first, 400, path="/usage?x")
        for bad in (b'{', b'[1,64,9]', b'{"region":64,"units":3}', usage(1, 64, "8"), usage(0, 64, 5),
                    usage(1, 65, 9), usage(1, 64, 0), usage(1, 64, 1_000_001)):
            check(b"{}", bad, 400)
        check(totals(1, 1, 24, 17), b' { "units": 17, "note": true, "region": 1, "account": 1 } ')
        check(totals(64, 64, 1_000_000, 1_000_007), usage(64, 64, 1_000_000))
        check(totals(1, 64, 31, 1_000_014), first)
        for style in range(4):
            total = (style + 1) * 129
            check(totals(8, 8, total, total), varied_usage((8, 8, 129), style))
    finally:
        conn.close()

    check_pipeline(port, digest)
    if qq_checks:
        check_head(port)
        check_progress(port)

    # Account 7 and region 9 each get 4,320 updates, crossing 2**32 independently.
    shared = [(7, 9, 1_000_000), (7, 2, 999_999), (3, 9, 999_998), (7, 9, 999_997)]
    check_concurrent(port, digest, shared, repeats=180)
    check_concurrent(port, digest, workload("varied", 0), sentinels=(6, 6), varied=True)
    return digest.hexdigest()


def check_workloads(port, cases):
    """Check every prepared request and both independent totals on a fresh server."""
    digest = sha256()
    accounts, regions = Counter(), Counter()
    with closing(connection(port)) as conn:
        for r, (tasks, payload) in enumerate(cases):
            for (account, region, units), body in zip(tasks, payload.splitlines(), strict=True):
                accounts[account] += units
                regions[region] += units
                actual = send(conn, body)
                expected = totals(account, region, accounts[account], regions[region])
                require(actual == expected, ("unexpected workload response", r, body, expected, actual))
                digest.update(body + b"\n" + actual + b"\n")
    return digest.hexdigest()


ACCOUNT_SEED, REGION_SEED = 23, 89


def check_concurrent(port, digest, tasks, *, sentinels=None, repeats=1, varied=False):
    seeds = (0, 0)
    if sentinels:
        probe(port, tasks, sentinels=sentinels)
        seeds = (ACCOUNT_SEED, REGION_SEED)
    clients = 8
    barrier = threading.Barrier(clients, timeout=10)

    def batch(worker):
        client = connection(port)
        try:
            client.connect()
            barrier.wait()
            replies = []
            for i in range(len(tasks) * repeats):
                j = (i + worker) % len(tasks)
                task = tasks[j]
                body = varied_usage(task, (j + worker) % 4) if varied else usage(*task)
                replies.append((j, send(client, body)))
            return replies
        finally:
            client.close()

    changes = defaultdict(list)
    updates = TopologicalSorter()
    with ThreadPoolExecutor(clients) as pool:
        for replies in pool.map(batch, range(clients)):
            previous = ()
            for i, message in replies:
                a, r, units = tasks[i]
                record = json.loads(message)
                local, area = record["account_units"], record["region_units"]
                require(type(local) is int and type(area) is int and message == totals(a, r, local, area),
                        ("unexpected response body", tasks[i], message))
                # Both updates follow the previous reply on this connection. Within a request,
                # each update only needs its own counter's predecessor.
                current = ((0, a, local), (1, r, area))
                for side, key, value in current:
                    changes[side, key].append((value - units, value))
                    updates.add((side, key, value), (side, key, value - units), *previous)
                previous = current
    # Increments may differ across requests sharing just one key. Their intervals must
    # tile each counter from its seed. Only the final total is independent of order.
    for (side, key), intervals in sorted(changes.items()):
        total = seeds[side]
        for start, end in sorted(intervals):
            require(start == total, (side, key, "lost, duplicate or misrouted increments", total, start))
            total = end
        digest.update(encode(side=side, key=key, updates=len(intervals), total=total) + b"\n")
    try:
        updates.prepare()
    except CycleError as exc:
        raise ValueError("impossible counter order across connections") from exc


def workload(profile, r):
    """Return disjoint account and region pairs with one increment size per pair."""
    if profile == "hot":
        return [(1 + 13 * r % 64, 1 + (37 * r + 7) % 64, 19 + 47 * r % 997)]
    require(profile in PROFILES, profile)
    # Two permutations of 10..63 keep request and identifier widths fixed.
    return [(10 + (13 * i + 5 * r) % 54, 10 + (17 * i + 37 * r + 7) % 54, 100 + (13 * i + 47 * r) % 900)
            for i in range(54)]


def varied_usage(task, style):
    account, region, units = task
    if style == 0:
        return usage(*task)
    if style == 1:
        return json.dumps(dict(units=units, region=region, account=account)).encode("ascii")
    if style == 2:
        row = dict(account=account, region=region, units=units, source="café")
        return json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    return encode(region=region, units=units, meta={"channel": "batch", "verified": False}, account=account)


def bodies(tasks, profile="spread"):
    if profile == "varied":
        return b"".join(varied_usage(task, i % 4) + b"\n" for i, task in enumerate(tasks))
    return b"".join(usage(*t) + b"\n" for t in tasks)


def probe(port, tasks, count=0, *, sentinels=None):
    """Seed or verify every pair through two independent sentinel counters."""
    if sentinels is None:
        a, r, _ = tasks[0]
        sentinels = (a % 64 + 1, r % 64 + 1) if len(tasks) == 1 else (1, 1)
    other_a, other_r = sentinels
    factor = 2 if count else 1
    local, area = factor * ACCOUNT_SEED, factor * REGION_SEED
    conn = connection(port)
    hits = []
    try:
        for index, (account, region, units) in enumerate(tasks, 1):
            first = send(conn, usage(account, other_r, ACCOUNT_SEED))
            second = send(conn, usage(other_a, region, REGION_SEED))
            step = index + (len(tasks) if count else 0)
            n = (json.loads(first)["account_units"] - local) // units
            require(0 <= n <= count, (account, n))
            require(first == totals(account, other_r, local + n * units, ACCOUNT_SEED * step), first)
            require(second == totals(other_a, region, REGION_SEED * step, area + n * units), second)
            hits.append(n)
    finally:
        conn.close()
    require(sum(hits) == count, (hits, count))
    return hits


def digit_prefixes(n, offset, step):
    """Count the ranks with at most each possible number of digits."""
    prefixes = [0]
    power = 10
    while power <= offset + n * step:
        prefixes.append(max(0, (power - 1 - offset) // step))
        power *= 10
    prefixes.append(n)
    return prefixes


def _at_most(prefixes, width):
    return prefixes[min(width, len(prefixes) - 1)] if width >= 0 else 0


def reply_bounds(account, region, digits):
    if digits < 2:
        return 0, 0, 0, 0
    n = account[-1]
    low, high = 0, n
    least = most = 0
    for split in range(digits + 1):
        left = _at_most(account, split)
        right = _at_most(region, digits - split)
        # Both short counters guarantee a hit. At least one must be short for a hit.
        low = max(low, left + right - n)
        high = min(high, left + _at_most(region, digits - split - 1))
        # A reply d bytes below this threshold fits both limits at exactly d + 1 splits.
        # Sum intersection bounds to constrain the combined counts at all smaller sizes.
        least += max(0, left + right - n)
        most += min(left, right)
    return low, high, least, most


def odd_widths(prefixes):
    return sum(prefixes[i] - prefixes[i - 1] for i in range(1, len(prefixes), 2))


class ReplySizes(NamedTuple):
    total: int
    minimum: int
    maximum: int
    cumulative: tuple[tuple[int, int, int, int], ...] = ()
    even: tuple[int, int] | None = None
    pairs: tuple[tuple[int, list[int], list[int]], ...] = ()

    def check_decreases(self, starts, replies, ready, ranks):
        # Both counters grow. A reply that finishes before a shorter one can start
        # needs a separate pair. Enough requests must have started to reach both sizes.
        larger = []
        for i in reversed(range(len(replies))):
            if not replies[i]:
                continue
            size = self.minimum + i
            needed = next(rank for width, rank in ranks.items() if width >= size)
            first = min(replies[i])
            latest = max(starts[i])
            for earlier, count in larger:
                if earlier >= latest:
                    continue
                total = needed + count
                require(len(self.pairs) > 1 and total <= len(ready), ("impossible reply size decrease", size))
                cutoff = ready[total - 1]
                if first < cutoff:
                    for start, end in zip(starts[i], replies[i], strict=True):
                        require(start <= earlier or end >= cutoff, ("impossible reply size decrease", size))
            larger.append((first, needed))

    def check_order(self, starts, replies, *, reverse=False):
        # The r-th update on each side has pair-local rank at most r from that end.
        # From the front take the widest possible counters, from the back the narrowest.
        choose = min if reverse else max
        left, right = {}, {}
        for fixed, account, region in self.pairs:
            for steps, prefix, extra in ((left, account, fixed), (right, region, 0)):
                for width, (lo, hi) in enumerate(zip(prefix, prefix[1:]), 1):
                    if lo < hi:
                        rank = prefix[-1] - hi if reverse else lo
                        value = width + extra
                        steps[rank] = choose(steps.get(rank, value), value)
        # Prefix sums of the byte limits at successive ranks.
        ready = sorted(chain.from_iterable(starts))
        a, b = left[0], right[0]
        limits = array("Q", [0])
        ranks = {}
        for rank in range(len(ready)):
            a = choose(a, left.get(rank, a))
            b = choose(b, right.get(rank, b))
            limits.append(limits[-1] + a + b)
            ranks.setdefault(a + b, rank + 1)
        if not reverse:
            self.check_decreases(starts, replies, ready, ranks)
        # Count the widest completed replies together. They need distinct updates
        # on each side, even if the two counters advance in different orders.
        streams = []
        for size, times in enumerate(replies, self.minimum):
            times.sort(reverse=reverse)
            streams.append(zip(times, repeat(size)))
        counts = Counter()
        widths = sorted(range(self.minimum, self.maximum + 1), reverse=not reverse)
        for t, size in merge(*streams, reverse=reverse):
            # Equal timestamps allow either order. Count from the end for lower bounds.
            n = len(ready) - bisect_left(ready, t) if reverse else bisect_right(ready, t)
            counts[size] += 1
            used = total = 0
            for width in widths:
                if counts[width]:
                    used += counts[width]
                    total += counts[width] * width
                    bound = limits[n] - limits[n - used]
                    valid = total >= bound if reverse else total <= bound
                    require(valid, ("impossible reply size for request times", used, total, bound))


def response_sizes(tasks, hits, count):
    # The two counters can report different ranks for the same request.
    require(len(tasks) == len(hits) > 0 and sum(hits) == count, "invalid per-pair request counts")
    total = 0
    lows, highs = [], []
    fewest_even = most_even = 0
    pairs = []
    for (a, r, units), n in zip(tasks, hits, strict=True):
        require(type(n) is int and n > 0, (a, r, n))
        fixed = len(totals(a, r, 0, 0)) - 2
        account, region = digit_prefixes(n, ACCOUNT_SEED, units), digit_prefixes(n, REGION_SEED, units)
        pairs.append((fixed, account, region))
        # Include the fixed bytes on the account side. An even reply needs matching parities.
        left, right = odd_widths(account), odd_widths(region)
        if fixed % 2:
            left = n - left
        fewest_even += abs(n - left - right)
        most_even += n - abs(left - right)
        total += n * fixed + sum(n - below for prefix in (account, region) for below in prefix[:-1])
        lows.append(len(totals(a, r, ACCOUNT_SEED + units, REGION_SEED + units)))
        highs.append(len(totals(a, r, ACCOUNT_SEED + n * units, REGION_SEED + n * units)))
    minimum, maximum = min(lows), max(highs)
    # These are necessary bounds on the lengths. They cannot validate the response bodies.
    cumulative = []
    for size in range(minimum, maximum):
        bounds = [reply_bounds(account, region, size - fixed) for fixed, account, region in pairs]
        cumulative.append(tuple(map(sum, zip(*bounds, strict=True))))
    return ReplySizes(total, minimum, maximum, tuple(cumulative), (fewest_even, most_even), tuple(pairs))
