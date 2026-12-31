"""Capture the native child once and recover weighted paths from macOS sample."""
import os
import re
import subprocess
import sys
import time
from collections import Counter

if __package__:
    from .build import digest
else:
    from build import digest

ROW = re.compile(r'^([+!:| \t]*)(\d+)\s+(.+)$')
SITE = re.compile(r'^(.+?)\s+\(in ([^)]+)\)')
NO_STACK = "[no stack]"
LINUX_RSS = "Linux peak RSS is approximate. Small runs can report zero or include memory from the launcher."


PC = re.compile(r'\+ ([0-9,.]+)\s+\[([0-9a-fA-Fx,.]+)\]\s*$')
NM = re.compile(r'^([0-9a-fA-F]+)\s+([A-Za-z])\s+(\S+)$', re.M)


def text_ranges(nm):
    """Image-relative starts, all symbol aliases and the next distinct boundary."""
    entries = [(int(addr, 16), kind, name) for addr, kind, name in NM.findall(nm)]
    headers = [pc for pc, kind, name in entries if name == "__mh_execute_header"]
    if len(headers) != 1:
        raise ValueError("missing or ambiguous native executable header")
    base, = headers
    return _ranges(entries, base, base)


def _ranges(entries, base, lower, upper=None):
    boundaries = sorted({pc - base for pc, _, _ in entries if pc >= lower and (upper is None or pc <= upper)}
                        | ({upper - base} if upper is not None else set()))
    ends = dict(zip(boundaries, boundaries[1:]))
    symbols = {}
    for pc, kind, name in entries:
        start = pc - base
        if kind in "tT" and lower <= pc and (upper is None or pc < upper) and start in ends and start > 0:
            symbols.setdefault(start, set()).add(name.removeprefix("_"))
    return {start: (ends[start], sorted(names)) for start, names in symbols.items()}


def direct_text_ranges(nm, commands):
    """Use Mach-O load commands for direct text bounds and image base."""
    segment = re.findall(r"^[ \t]*segname __TEXT\s+vmaddr (0x[0-9a-fA-F]+)\s+vmsize (0x[0-9a-fA-F]+)", commands, re.M)
    section = re.findall(r"^[ \t]*sectname __text\s+segname __TEXT\s+addr (0x[0-9a-fA-F]+)\s+size (0x[0-9a-fA-F]+)", commands, re.M)
    if len(segment) != 1 or len(section) != 1:
        raise ValueError("missing or ambiguous direct executable text bounds")
    base, extent = (int(value, 16) for value in segment[0])
    start, size = (int(value, 16) for value in section[0])
    if not base < start < start + size <= base + extent:
        raise ValueError("invalid direct executable text bounds")
    entries = [(int(addr, 16), kind, name) for addr, kind, name in NM.findall(nm)]
    return _ranges(entries, base, start, start + size)


def location(label, name, load, ranges, limit):
    """sample can combine several offsets in one row without their weights."""
    pc = PC.search(label)
    if not pc or load is None:
        return None
    offsets, addresses = [s.removesuffix(",...").split(",") for s in pc.groups()]
    if len(offsets) != len(addresses):
        raise ValueError("mismatched sample addresses and symbol offsets")
    deltas = [int(x) for x in offsets]
    relative = [int(x, 16) - load for x in addresses]
    if limit is not None and any(not 0 <= pc < limit for pc in relative):
        raise ValueError("sampled PC outside executable image")
    start = relative[0] - deltas[0]
    if start not in ranges:
        return None
    end, names = ranges[start]
    if name not in names or any(addr - delta != start or addr >= end
                                for addr, delta in zip(relative, deltas)):
        return None
    single = relative[0] if "," not in pc[1] and "," not in pc[2] else None
    return start, end, names, single


def parse_sample(text, image, mapping, ranges=None, limit=None):
    """Each printed count is inclusive of its immediate children, per thread."""
    _, start, rest = text.partition("Call graph:\n")
    graph, end, _ = rest.partition("\nTotal number in stack")
    if not start or not end or text.count("Call graph:\n") != 1:
        raise ValueError("missing or incomplete call graph, use a longer workload")
    pending, frames, stacks = [], {}, Counter()
    base = re.search(r"^Load Address:\s+(0x[0-9a-fA-F]+)\s*$", text, re.M)
    load = int(base[1], 16) if base else None
    sites, owners = Counter(), {}
    threads = set()
    total = 0

    def close():
        _, left, key, located, offset = pending.pop()
        if left:
            path = tuple(node[2] for node in pending[1:]) + (key,)
            stacks[path] += left
            if located:
                sites[path, offset] += left

    for line in graph.splitlines():
        if not line.strip():
            continue
        row = ROW.fullmatch(line)
        if not row:
            raise ValueError("unrecognized sample call graph row")
        indent, count, label = row.groups()
        level, n = len(indent.expandtabs()), int(count)
        if not n:
            raise ValueError("empty call graph row")
        while pending and pending[-1][0] >= level:
            close()
        located, offset = False, None
        thread = re.match(r"Thread_\d+\b", label) and not SITE.match(label)
        if not pending:
            if not thread:
                raise ValueError("expected thread totals in call graph")
            total += n
            threads.add(label.split()[0].rstrip(":"))
            key = NO_STACK
        else:
            if thread or level != pending[-1][0] + 2 or n > pending[-1][1]:
                raise ValueError("inconsistent call graph counts or indentation")
            pending[-1][1] -= n
            site = SITE.match(label)
            name, module = site.groups() if site else (label.split("  [")[0], "?")
            key = name if module == image else module + "!" + name
            match = mapping.get(name) if module == image else None
            frame = dict(image=module, symbol=name, **(match or {"name": name}))
            if module == image and ranges is not None:
                loc = location(label, name, load, ranges, limit)
                if loc:
                    start, stop, names, offset = loc
                    if len(names) > 1:
                        prefix = "qqf_" if any(s.startswith("qqf_") for s in names) else ""
                        key = f"{prefix}[shared+0x{start:x}]"
                        frame = dict(image=image, symbol=key, alias_count=len(names),
                                     name=f"shared at +0x{start:x} ({len(names)} symbols)")
                        if key not in owners:
                            owners[key] = [dict(symbol=s, **mapping.get(s, {})) for s in names]
                    elif key in frames and frames[key]["image_start"] != start:
                        key += f"@0x{start:x}"
                    frame.update(image_start=start, image_end=stop)
                    located = True
                else:
                    # A numeric name alone cannot identify a folded or relocated function.
                    key += " [unverified]"
                    frame = dict(image=image, symbol=key, name=key)
            frames[key] = frame
        pending.append([level, n, key, located, offset])
    while pending:
        close()
    if not total or sum(stacks.values()) != total:
        raise ValueError("no complete thread samples, use a longer workload")
    if (NO_STACK,) in stacks:
        frames[NO_STACK] = dict(image="?", name=NO_STACK, symbol=NO_STACK)
    paths = {path: i for i, path in enumerate(sorted(stacks))}
    leaves = [[paths[path], pc, n] for (path, pc), n in sites.items()]
    return dict(threads=len(threads), samples=total, frames=frames, shared_symbols=owners,
                stacks=[[list(path), stacks[path]] for path in paths], leaf_sites=leaves)


def run_child(command, output, sampler=None, collect=None):
    """Collect just the target's rusage, excluding compiler, sampler and reporter."""
    start = time.monotonic_ns()
    with output.open("wb") as stream, subprocess.Popen(command, stdout=stream) as child:
        monitor = None
        try:
            if sampler:
                monitor = subprocess.Popen(sampler(child.pid), stdout=subprocess.DEVNULL,
                                           stderr=subprocess.PIPE)
            if collect:
                try:
                    collect(child.pid)
                except (OSError, ValueError):
                    # A measurement error should not interrupt a running program.
                    child.wait()
                    raise
            _, status, usage = os.wait4(child.pid, 0)
            child.returncode = os.waitstatus_to_exitcode(status)
            elapsed = time.monotonic_ns() - start
        finally:
            if child.returncode is None:
                child.kill()
                child.wait()
            if monitor:
                _, message = monitor.communicate()
    if child.returncode:
        raise ValueError(f"target exited with status {child.returncode}")
    if monitor and monitor.returncode:
        raise ValueError("sampler failed, use a longer workload. " + message.decode(errors="replace").strip())
    return dict(pid=child.pid, elapsed_ns=elapsed, user_ns=round(usage.ru_utime * 1e9),
                system_ns=round(usage.ru_stime * 1e9),
                max_rss_bytes=usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
                stdout_bytes=output.stat().st_size, stdout_sha256=digest(output))


def image_bounds(text, name, pid, uuid):
    """Match one PID and UUID. Binary Images prints inclusive end addresses."""
    processes = re.findall(r"^Process:[ \t]+(.+?)[ \t]+\[(\d+)\][ \t]*$", text, re.M)
    if processes != [(name, str(pid))] or pid < 1:
        raise ValueError("sample PID or process name does not match the measured child")
    addresses = re.findall(r"^Load Address:\s+(0x[\da-fA-F]+)\s*$", text, re.M)
    if len(addresses) != 1:
        raise ValueError("missing or ambiguous executable load address")
    load = int(addresses[0], 16)
    images = text.split("Binary Images:")
    if len(images) == 1 and "Binary images description not available" in text:
        # sample can attach before dyld has published the image list.
        if f"(in {name})" not in text:
            raise ValueError("missing target frames and executable image list")
        return load, None
    pattern = rf"^\s*(0x[\da-f]+)\s+-\s+(0x[\da-f]+)\s+\+?{re.escape(name)}\s+.*?<([^>]+)>"
    rows = re.findall(pattern, images[-1], re.I | re.M)
    if len(images) != 2 or len(rows) != 1 or rows[0][2].upper() != uuid.upper():
        raise ValueError("sample executable UUID missing, ambiguous or different")
    first, last = (int(s, 16) for s in rows[0][:2])
    if first != load or last < first:
        raise ValueError("inconsistent image load address or extent")
    return load, last - first + 1


def capture(binary, args, duration, interval, mapping, *, direct=False):
    if sys.platform != "darwin":
        raise ValueError("native sample capture needs macOS")
    dump = subprocess.check_output(["xcrun", "dwarfdump", "--uuid", binary], text=True)
    identity = re.search(r"UUID: ([0-9A-Fa-f-]{36})", dump)
    if not identity:
        raise ValueError("no executable UUID")
    symbols = subprocess.check_output(["xcrun", "nm", "-n", binary], text=True)
    ranges = (direct_text_ranges(symbols, subprocess.check_output(["xcrun", "otool", "-l", binary], text=True))
              if direct else text_ranges(symbols))
    dest = binary.parent / "sample.txt"

    def sampler(pid):
        return ["/usr/bin/sample", str(pid), str(duration), str(interval),
                "-mayDie", "-fullPaths", "-file", dest]

    run = run_child([binary, *args], binary.parent / "stdout", sampler)
    if not dest.is_file():
        raise ValueError("sampler returned no data, use a longer workload")
    text = dest.read_text()
    uuid = identity[1].upper()
    _, limit = image_bounds(text, binary.name, run.pop("pid"), uuid)
    return dict(method="macos.sample", unit="thread_samples", image_uuid=uuid,
                sample_uuid_verified=limit is not None,
                interval_ms=interval, requested_seconds=duration, run=run,
                **parse_sample(text, binary.name, mapping, ranges, limit=limit))
