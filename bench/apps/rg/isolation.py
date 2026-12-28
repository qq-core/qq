"""Capture evidence for Linux hardware threads sharing the measured cores."""

SAMPLE_PERCENT = 5
PROGRAM_PERCENT = 1
MAX_MEASURED_CPUS = 64
# The launcher uses int CPU IDs and uint64_t counters on Linux x86-64.
MAX_CPU_ID = (1 << 31) - 1
MAX_CPU_DIGITS = len(str(MAX_CPU_ID))
MAX_COUNTER = (1 << 64) - 1
MAX_COUNTER_DIGITS = len(str(MAX_COUNTER))
# /proc/stat exports CPU time at the fixed Linux x86-64 userspace clock rate.
LINUX_CLOCK_TICKS = 100
# Bound topology expansion independently of the host replaying the receipt.
MAX_TOPOLOGY_CPUS = 8192
COUNTER_NOTE = ("/proc/stat rounds CPU time to clock ticks. /proc/schedstat charges task runtime when tasks "
                "switch out. The checks apply to observed activity.")


def is_u64(value):
    return type(value) is int and 0 <= value <= MAX_COUNTER


def valid_clock_ticks(value):
    return type(value) is int and value == LINUX_CLOCK_TICKS


def valid_measured_cpus(cpus):
    return (isinstance(cpus, list) and 1 <= len(cpus) <= MAX_MEASURED_CPUS
            and all(type(cpu) is int and 0 <= cpu <= MAX_CPU_ID for cpu in cpus)
            and len(set(cpus)) == len(cpus))


def cpu_group(listed, budget):
    if not isinstance(listed, str) or not 1 <= len(listed) <= budget * (2 * MAX_CPU_DIGITS + 2):
        return None
    group = set()
    for part in listed.split(","):
        ends = part.split("-", 1)
        if any(len(end) > MAX_CPU_DIGITS or not end.isascii() or not end.isdecimal() for end in ends):
            return None
        low, high = int(ends[0]), int(ends[-1])
        if not low <= high <= MAX_CPU_ID:
            return None
        span = range(low, high + 1)
        if len(span) > budget - len(group) or not group.isdisjoint(span):
            return None
        group.update(span)
    return group


def siblings(host):
    """Return the other hardware threads, or None for unavailable topology."""
    if not isinstance(host, dict):
        return None
    cpus, lists = host.get("cpus"), host.get("siblings")
    ticks = host.get("clock_ticks")
    if (not valid_measured_cpus(cpus) or not isinstance(lists, list) or len(cpus) != len(lists)
            or not valid_clock_ticks(ticks)):
        return None
    seen = set()
    for cpu, listed in zip(cpus, lists):
        group = cpu_group(listed, MAX_TOPOLOGY_CPUS - len(seen))
        if group is None or cpu not in group or not seen.isdisjoint(group):
            return None
        seen.update(group)
    return sorted(seen - set(cpus))


def decode_fields(line, count):
    fields = line.split(maxsplit=count)
    if len(fields) != count or any(len(field) > MAX_COUNTER_DIGITS or not field.isdigit() for field in fields):
        raise ValueError("Invalid sibling counter fields in the timing launcher output")
    values = list(map(int, fields))
    if not all(map(is_u64, values)):
        raise ValueError("Invalid sibling counter values in the timing launcher output")
    return values


def decode(lines, cpus):
    if lines == [b"unavailable"]:
        return None
    if len(lines) != len(cpus) + 1:
        raise ValueError("Unexpected sibling counter row count in the timing launcher output")
    points = decode_fields(lines[0], 6)
    rows = [decode_fields(line, 5) for line in lines[1:]]
    if [row[0] for row in rows] != cpus:
        raise ValueError("Unexpected sibling CPUs in the timing launcher output")
    return dict(window_ns=points, counters={str(cpu): values for cpu, *values in rows})


def deltas(evidence, cpus, ns):
    if not isinstance(evidence, dict) or not cpus:
        raise ValueError("Unexpected saved sibling counters")
    points, counters = evidence.get("window_ns"), evidence.get("counters")
    if (not isinstance(points, list) or len(points) != 6 or not all(map(is_u64, points))
            or points != sorted(points) or points[3] - points[2] != ns):
        raise ValueError("Sibling counter snapshots do not bracket the sample")
    if (not isinstance(counters, dict) or len(counters) != len(cpus)
            or any(str(cpu) not in counters for cpu in cpus)):
        raise ValueError("Wrong sibling CPUs in the saved sample")
    out = {}
    for cpu in cpus:
        values = counters[str(cpu)]
        if not isinstance(values, list) or len(values) != 4 or not all(map(is_u64, values)):
            raise ValueError(f"Invalid sibling counters for CPU {cpu}")
        busy0, runtime0, busy1, runtime1 = values
        if busy1 < busy0 or runtime1 < runtime0:
            raise ValueError(f"Sibling counters decreased for CPU {cpu}")
        out[cpu] = (busy1 - busy0, runtime1 - runtime0)
    return out


def sample_windows(rows, cpus):
    previous_end, previous_counters = 0, None
    for row in rows:
        for sample in row["samples"]:
            evidence = sample.get("sibling_counters")
            if evidence is None:
                yield row, sample, None
                continue
            window = deltas(evidence, cpus, sample["ns"])
            points, counters = evidence["window_ns"], evidence["counters"]
            if points[0] < previous_end:
                raise ValueError("Sibling counter snapshots overlap between samples")
            if previous_counters is not None:
                for cpu, values in counters.items():
                    before = previous_counters[cpu]
                    if values[0] < before[2] or values[1] < before[3]:
                        raise ValueError(f"Sibling counters decreased between samples on CPU {cpu}")
            previous_end, previous_counters = points[-1], counters
            yield row, sample, window


def validate_windows(rows, cpus):
    for _ in sample_windows(rows, cpus):
        pass


def over_limit(counters, ns, ticks, percent):
    if not valid_clock_ticks(ticks):
        raise ValueError("Unexpected Linux clock tick rate in the saved observations")
    # Use the timed interval as the denominator even though the snapshots enclose it.
    return [cpu for cpu, (busy, runtime) in counters.items()
            if 100 * runtime > percent * ns or 100_000_000_000 * busy > percent * ticks * ns]


def assess(rows, host):
    """Recompute the case verdict using only the saved topology and observations."""
    cpus = siblings(host)
    result = dict(siblings=cpus, sample_percent=SAMPLE_PERCENT, program_percent=PROGRAM_PERCENT)
    if cpus is None:
        return dict(result, status="diagnostic", reason="Cannot identify distinct physical cores from saved topology")
    if not rows:
        return dict(result, status="diagnostic", reason="No saved search samples")
    if not cpus:
        return dict(result, status="qualified", reason="The saved topology reports no other threads on these cores")
    ticks = host["clock_ticks"]
    missing, samples_over, totals, elapsed = [], [], {}, {}
    for row, sample, window in sample_windows(rows, cpus):
        name, ns = sample["name"], sample["ns"]
        locator = dict(round=row["index"] + 1, program=name)
        if window is None:
            missing.append(locator)
            continue
        bad = over_limit(window, ns, ticks, SAMPLE_PERCENT)
        if bad:
            samples_over.append(dict(locator, cpus=bad))
        elapsed[name] = elapsed.get(name, 0) + ns
        total = totals.setdefault(name, dict.fromkeys(cpus, (0, 0)))
        for cpu, (busy, runtime) in window.items():
            old_busy, old_runtime = total[cpu]
            total[cpu] = (old_busy + busy, old_runtime + runtime)
    if missing:
        return dict(result, status="diagnostic", reason="Sibling counters are unavailable for some samples",
                    unavailable_samples=missing, samples_over_limit=samples_over)
    programs_over = {name: bad for name, counters in totals.items()
                     if (bad := over_limit(counters, elapsed[name], ticks, PROGRAM_PERCENT))}
    reason = "A sibling CPU counter exceeded a limit" if samples_over or programs_over else None
    return dict(result, status="diagnostic" if reason else "qualified", reason=reason,
                samples_over_limit=samples_over, programs_over_limit=programs_over)
