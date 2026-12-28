"""Read the Linux CPU counters shared by the gzip and HTTP observers."""

from pathlib import Path
from time import monotonic_ns

from apps.rg.isolation import is_u64

BUSY_FIELDS = (0, 1, 2, 5, 6, 7)


def counters(text, cpus, indices):
    names = {f"cpu{cpu}": cpu for cpu in cpus}
    values = {}
    last = max(indices)
    for line in text.splitlines():
        parts = line.split(maxsplit=last + 2)
        if not parts or parts[0] not in names:
            continue
        name, *fields = parts
        cpu = names[name]
        if cpu in values or len(fields) <= last:
            raise ValueError(f"invalid Linux counters for CPU {cpu}")
        row = [fields[i] for i in indices]
        if not all(s.isascii() and s.isdecimal() and len(s) <= 20 for s in row):
            raise ValueError(f"invalid Linux counters for CPU {cpu}")
        value = sum(map(int, row))
        if not is_u64(value):
            raise ValueError(f"Linux counters exceed uint64 for CPU {cpu}")
        values[cpu] = value
    if values.keys() != set(cpus):
        raise ValueError("missing Linux sibling counters")
    return values


def snapshot(cpus):
    begin = monotonic_ns()
    cpu_stat = Path("/proc/stat").read_text(encoding="ascii")
    scheduler = Path("/proc/schedstat").read_text(encoding="ascii")
    end = monotonic_ns()
    if scheduler.partition("\n")[0] not in {"version 15", "version 16", "version 17"}:
        raise ValueError("unsupported Linux schedstat version for sibling observations")
    busy = counters(cpu_stat, cpus, BUSY_FIELDS)
    runtime = counters(scheduler, cpus, (6,))
    return begin, end, {cpu: [busy[cpu], runtime[cpu]] for cpu in cpus}


def window(before, started, finished, after):
    begin, begin_done, first = before
    end, end_done, last = after
    return dict(window_ns=[begin, begin_done, started, finished, end, end_done],
                counters={str(cpu): values + last[cpu] for cpu, values in first.items()})
