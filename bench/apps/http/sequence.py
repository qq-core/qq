"""Check whether a varied batch admits an account-then-region update order.

Run with a prepared Linux HTTP build directory. Each socket replays the same
requests against each server. This command checks response histories only.
"""

import argparse
from array import array
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import check
from check import require


def account_first(updates):
    """Find a placement for both increments between each request and its reply."""
    n = len(updates)
    starts, ends, account = [-1] * n, [-1] * n, [-1] * n
    for begin, end, local, region in updates:
        require(1 <= local <= n and 1 <= region <= n, ("counter rank", local, region, n))
        a, r = local - 1, region - 1
        require(starts[a] < 0 and ends[r] < 0, ("duplicate counter rank", local, region))
        starts[a], ends[r], account[r] = begin, end, a

    # Put each account update as early as its predecessors permit. Each region
    # update follows both its own account update and the previous region update.
    for i in range(1, n):
        starts[i] = max(starts[i], starts[i - 1])
    earliest = -1
    for a, end in zip(account, ends, strict=True):
        earliest = max(earliest, starts[a])
        require(earliest < end, ("no account-first order", earliest, end))


# HTTP field values and reason phrases allow tabs and bytes above ASCII.
FIELD_TEXT = re.compile(rb"[\t\x20-\x7e\x80-\xff]*")


def response(wire):
    """Verify a single length-delimited reply on a persistent connection."""
    head, sep, body = wire.partition(b"\r\n\r\n")
    line, *headers = head.split(b"\r\n")
    require(sep and line.startswith(b"HTTP/1.1 200 ") and FIELD_TEXT.fullmatch(line), line)
    fields = {}
    for header in headers:
        name, colon, value = header.partition(b":")
        name = name.lower()
        require(colon and re.fullmatch(rb"[a-z0-9-]+", name) and name not in fields, header)
        require(FIELD_TEXT.fullmatch(value), header)
        fields[name] = value.strip(b" \t")
    require(fields.get(b"content-type") == b"application/json", headers)
    require(fields.get(b"content-length") == str(len(body)).encode() and b"transfer-encoding" not in fields, headers)
    require(fields.get(b"connection", b"keep-alive").lower() == b"keep-alive", headers)
    return body


def update(body, task):
    a, r, units = task
    row = json.loads(body)
    require(isinstance(row, dict), ("response object", body))
    local, area = row.get("account_units"), row.get("region_units")
    require(type(local) is int and type(area) is int and body == check.totals(a, r, local, area),
            ("unexpected response", task, body))
    left, x = divmod(local - check.ACCOUNT_SEED, units)
    right, y = divmod(area - check.REGION_SEED, units)
    require(x == y == 0, ("unexpected counter increment", task, body))
    return left, right


def replay(data, tasks, hits, width, count):
    """Check a closed loop with one outstanding request on each connection."""
    size = len(tasks)
    require(1 <= width <= count and 1 <= size <= count, "invalid batch dimensions")
    require(len({a for a, _, _ in tasks}) == len({r for _, r, _ in tasks}) == size, "overlapping pairs")
    pending = [(i, i) for i in range(width)]
    next_event = width
    times = array("Q", [0]) * (2 * count)
    histories = [[] for _ in tasks]
    overlapping = set()
    stream = BytesIO(data)
    total = 0
    for _ in range(count):
        header = stream.readline(256)
        require(re.fullmatch(rb"[0-9]+(?: [0-9]+){6}\n", header), ("invalid record", header))
        ticket, entry, begin, end, start, stop, n = map(int, header.split())
        cycle, offset = divmod(ticket, size)
        require(ticket < count and entry == (cycle + offset) % size, ("unexpected input", header))
        slot = ticket % width
        require(pending[slot] == (ticket, begin) and end == next_event, ("out of order", header))
        require(0 < start < stop < 2**64 and stop - start <= 10_000_000_000, ("request clock", header))
        times[begin], times[end] = start, stop
        pending[slot] = None
        next_event += 1
        if ticket + width < count:
            pending[slot] = (ticket + width, next_event)
            next_event += 1

        require(1 <= n <= 2048, ("response length", n))
        wire = stream.read(n)
        require(len(wire) == n, "incomplete reply")
        body = response(wire)
        total += len(body)
        history = histories[entry]
        # Replies arrive in end order. The last end covers all earlier intervals.
        if history and begin < history[-1][1]:
            overlapping.add(entry)
        history.append((begin, end, *update(body, tasks[entry])))
    require(not stream.read(1) and not any(pending) and next_event == 2 * count, "unexpected trace length")
    require(all(x <= y for x, y in zip(times, times[1:])), "reversed clock")
    require([len(h) for h in histories] == hits, "request counts differ from the final probes")
    for history in histories:
        account_first(history)
    require(check.response_sizes(tasks, hits, count).total == total, "unexpected response byte count")
    return total, len(overlapping)


def check_batch_size(width, count, pairs):
    import run

    require(1 <= width <= max(run.CONNECTIONS) and max(width, pairs) <= count <= 1_000_000,
            "batch size out of range")
    run.check_file_limit(width)


def check_build(build, qq, cpus, width, count):
    import load
    import run
    from build import HERE, ROOT, check_app

    manifest = run.read(build / "build.json")
    require("qq" in manifest["arms"], "expected a prepared qq server")
    run.verify(build, manifest, live=True)
    tasks = check.workload("varied", 0)
    check_batch_size(width, count, len(tasks))
    require(1 <= len(cpus) <= 256 and len(set(cpus)) == len(cpus) and set(cpus) <= os.sched_getaffinity(0),
            "invalid server CPUs")
    payload = check.bodies(tasks, "varied")
    source = HERE / "clients/sequence.qq"
    check_app(qq, source, cutover=True)
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        client = Path(tmp) / "sequence"
        subprocess.run([qq, "build", "--release", source, "-o", client], check=True,
                       env=dict(os.environ, QQ_STD=str(ROOT / "std")))
        for name in manifest["arms"]:
            exe = build / name

            def observe(launcher):
                return load.placement(launcher, exe, cpus)

            with load.server(build / "measure", exe, cpus, {}, observe) as port:
                check.probe(port, tasks)
                result = subprocess.run([client, str(port), str(width), str(count)], input=payload,
                                        stdout=subprocess.PIPE, timeout=120, check=True)
                hits = check.probe(port, tasks, count)
            total, overlap = replay(result.stdout, tasks, hits, width, count)
            results.append(f"{name} checked {count} responses on {width} connections, {total} body bytes, "
                           f"{overlap}/{len(tasks)} pairs with overlapping client requests")
    run.verify(build, manifest, live=True)
    print("\n".join(results))


if __name__ == "__main__":
    from build import ROOT

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--qq", type=Path, default=os.environ.get("QQ_BIN", ROOT / "bin/qq"))
    parser.add_argument("--server-cpus", nargs="+", type=int, required=True)
    parser.add_argument("--connections", type=int, default=64)
    parser.add_argument("--requests", type=int, default=100_000)
    args = parser.parse_args()
    check_build(args.build.resolve(), args.qq.resolve(), args.server_cpus, args.connections, args.requests)
