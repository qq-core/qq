"""Sample the user CPU time of one direct Linux executable with perf_event_open."""
import ctypes
import mmap
import os
import platform
import select
import shutil
import struct
import subprocess
import sys
import time
from array import array
from bisect import bisect_left, bisect_right
from collections import Counter
from contextlib import ExitStack
from io import BytesIO

if __package__:
    from . import sampling
    from .report import RUNTIME, UNMAPPED
else:
    import sampling
    from report import RUNTIME, UNMAPPED


# ELF e_machine, Linux syscall number.
ARCH = {"x86_64": (62, 298), "aarch64": (183, 241)}
USER = (1 << 64) - 512  # PERF_CONTEXT_USER
SAMPLE = struct.Struct("<QIIQQ")  # IP, PID/TID, monotonic time, callchain length
HEADER = struct.Struct("<IHH")
HEAD, TAIL = 1024, 1032  # perf_event_mmap_page


class _Symbols:
    """Compact parallel arrays. Decode a symbol name only if its range was sampled."""
    def __init__(self, strings, table, text, start, length):
        self.strings = strings
        self.starts, self.ends, self.names = array("Q"), array("Q"), array("I")
        symbol = struct.Struct("<IBBHQQ")
        if len(table) % symbol.size or not strings.endswith(b"\0"):
            raise ValueError("incomplete ELF symbol data")
        # Sort compact offsets instead of retaining a Python object per record.
        order = sorted(range(0, len(table), symbol.size), key=lambda i: struct.unpack_from("<Q", table, i + 8)[0])
        # In both static Linux backends all user functions precede the generated initializer.
        # Older compilers could leave a user function with the spelling of an unused helper.
        init = strings.find(b"\0__qq_init\0") + 1
        self.runtime_start = None
        for i in order:
            offset, info, _, index, lo, size = symbol.unpack_from(table, i)
            if index != text or info & 15 != 2 or not size:
                continue
            hi = lo + size
            if offset >= len(strings) or not strings[offset] or not start <= lo < hi <= start + length:
                raise ValueError("invalid function range")
            if self.ends and lo < self.ends[-1] and (lo != self.starts[-1] or hi != self.ends[-1]):
                raise ValueError("overlapping function symbols")
            self.starts.append(lo)
            self.ends.append(hi)
            self.names.append(offset)
            if init and offset == init:
                self.runtime_start = hi
        if not self.starts:
            raise ValueError("missing ELF function symbols")

    def find(self, pc):
        i = bisect_right(self.starts, pc) - 1
        return i if i >= 0 and pc < self.ends[i] else -1

    def labels(self, i):
        first = bisect_left(self.starts, self.starts[i])
        return sorted({self.strings[j:self.strings.index(b"\0", j)].decode() for j in self.names[first:i+1]})


def _elf(binary):
    """Index only direct static ET_EXEC images, keeping exact function extents."""
    with binary.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        try:
            ident, kind, machine, _, _, ph, sh, _, _, psz, pn, ssz, sn, si = struct.unpack_from(
                "<16sHHIQQQIHHHHHH", data)
            if (not ident.startswith(b"\x7fELF\x02\x01\x01") or kind != 2 or machine not in (62, 183)
                    or psz != 56 or ssz != 64 or ph + pn * psz > len(data) or sh + sn * ssz > len(data)):
                raise ValueError("expected a direct x86_64 or aarch64 Linux executable")
            segments = [struct.unpack_from("<IIQQQQQQ", data, ph + i * psz) for i in range(pn)]
            if any(h[0] in (2, 3) for h in segments):
                raise ValueError("expected a static executable")
            base = min(h[3] for h in segments if h[0] == 1)
            sections = [struct.unpack_from("<IIQQQQIIQQ", data, sh + i * ssz) for i in range(sn)]

            def contents(h):
                off, size = h[4:6]
                if off + size > len(data):
                    raise ValueError("truncated ELF section")
                return data[off:off + size]

            names = contents(sections[si])
            by_name = {names[h[0]:names.index(b"\0", h[0])]: i for i, h in enumerate(sections)}
            text = by_name[b".text"]
            _, _, flags, start, _, length, *_ = sections[text]
            if (not flags & 4 or start <= base or not sections[by_name[b".debug_line"]][5]
                    or not any(h[0] == 1 and h[1] & 1 and h[3] <= start and start + length <= h[3] + h[5]
                               for h in segments)):
                raise ValueError("missing executable text or line information")
            syms = sections[by_name[b".symtab"]]
            strings = contents(sections[syms[6]])
            return machine, base, _Symbols(strings, contents(syms), text, start, length)
        except (IndexError, KeyError, struct.error) as exc:
            raise ValueError("expected a complete --profile ELF image") from exc


def _lines(binary, pcs):
    """Query just the observed entries and leaf PCs, in one DWARF lookup."""
    if not pcs:
        return {}
    result = subprocess.run(["addr2line", "-e", binary], input="".join(f"{pc:x}\n" for pc in pcs).encode(),
                            capture_output=True, check=True)
    if result.stdout.count(b"\n") != len(pcs) or result.stderr:
        raise ValueError("could not read matching DWARF line information")
    paths, lines = {}, {}
    for pc, row in zip(pcs, BytesIO(result.stdout)):
        name, _, number = row.rstrip().rpartition(b":")
        if name and name != b"??" and number.isdigit() and int(number):
            if name not in paths:
                paths[name] = name.decode()
            lines[pc] = paths[name], int(number)
    return lines


def _frame(binary, base, ranges, i, frames, owners, entries):
    if i < 0:
        frames[UNMAPPED] = dict(image="?", symbol=UNMAPPED, name=UNMAPPED)
        return UNMAPPED
    lo, hi, names = ranges.starts[i], ranges.ends[i], ranges.labels(i)
    if len(names) > 1:
        name = key = f"[shared+0x{lo-base:x}]"
        owners[key] = [dict(symbol=s, name=s) for s in names]
    else:
        name = names[0]
        key = f"{name}@0x{lo-base:x}"
        entries[key] = lo
    frames[key] = dict(image=binary.name, symbol=name, name=name, image_start=lo-base, image_end=hi-base)
    if key in owners:
        frames[key]["alias_count"] = len(names)
    return key


def _paths(binary, base, ranges, samples):
    frames, owners, stacks, sites, entries, leaves = {}, {}, Counter(), Counter(), {}, set()
    keys = {}
    for pcs, n in samples.items():
        path = []
        for pc in reversed(pcs):
            i = ranges.find(pc)
            if i not in keys:
                keys[i] = _frame(binary, base, ranges, i, frames, owners, entries)
            path.append(keys[i])
        path = tuple(path)
        stacks[path] += n
        if path[-1] != UNMAPPED:
            sites[path, pcs[0]-base] += n
            if path[-1] in entries:
                leaves.add(pcs[0])
    lines = _lines(binary, sorted(leaves.union(entries.values())))
    for key, addr in entries.items():
        if addr in lines:
            frames[key]["file"], frames[key]["line"] = lines[addr]
        elif ranges.runtime_start is not None and addr >= ranges.runtime_start and frames[key]["name"] in RUNTIME:
            frames[key]["runtime"] = True
    paths = {p: i for i, p in enumerate(sorted(stacks))}
    return dict(frames=frames, shared_symbols=owners, stacks=[[list(p), stacks[p]] for p in paths],
                leaf_sites=sorted([paths[p], offset, n] for (p, offset), n in sites.items()),
                pc_lines=[[pc-base, *lines[pc]] for pc in sorted(leaves) if pc in lines])


def _rings(resources, arch, interval):
    # One inherited event per eligible CPU. Linux rejects mmap on inherited
    # events with cpu=-1. Disabled until exec, so the launcher is never sampled.
    disabled, inherit, exclude_kernel, exclude_hv = 1, 2, 1 << 5, 1 << 6
    comm, enable_on_exec, user_chain, comm_exec, use_clockid = 1 << 9, 1 << 12, 1 << 21, 1 << 24, 1 << 25
    flags = (disabled | inherit | exclude_kernel | exclude_hv | comm | enable_on_exec
             | user_chain | comm_exec | use_clockid)
    # PERF_TYPE_SOFTWARE / PERF_COUNT_SW_CPU_CLOCK. Bit fields match SAMPLE above.
    fields = 1 | 2 | 4 | 32  # IP, TID, TIME, CALLCHAIN
    attr = struct.pack("<IIQQQQQI40xi", 1, 96, 0, interval * 1_000_000, fields, 0, flags, 64, time.CLOCK_MONOTONIC)
    syscall = ctypes.CDLL(None, use_errno=True).syscall
    rings = []
    for cpu in sorted(os.sched_getaffinity(0)):
        fd = syscall(ARCH[arch][1], attr, 0, cpu, -1, 8)  # PERF_FLAG_FD_CLOEXEC
        if fd < 0:
            err = ctypes.get_errno()
            raise OSError(err, "perf_event_open failed before launch, " + os.strerror(err))
        resources.callback(os.close, fd)
        length = max(128 * 1024, mmap.PAGESIZE)
        ring = resources.enter_context(mmap.mmap(fd, mmap.PAGESIZE + length, flags=mmap.MAP_SHARED))
        if struct.unpack_from("<QQ", ring, HEAD + 16) != (mmap.PAGESIZE, length):
            raise ValueError("unexpected perf event ring layout")
        rings.append((fd, ring))
    return rings


def _atomics(arch):
    # x86-64 has acquire/release ordering for aligned native 64-bit loads and
    # stores. Use the system's atomic operations on weakly ordered Arm cores.
    if arch == "x86_64":
        return (lambda ring: ctypes.c_uint64.from_buffer(ring, HEAD).value,
                lambda ring, pos: setattr(ctypes.c_uint64.from_buffer(ring, TAIL), "value", pos))
    lib = ctypes.CDLL("libatomic.so.1")
    load, store = lib.__atomic_load_8, lib.__atomic_store_8
    load.restype = ctypes.c_uint64
    load.argtypes = [ctypes.c_void_p, ctypes.c_int]
    store.restype = None
    store.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_int]
    return (lambda ring: load(ctypes.byref(ctypes.c_uint64.from_buffer(ring, HEAD)), 2),
            lambda ring, pos: store(ctypes.byref(ctypes.c_uint64.from_buffer(ring, TAIL)), pos, 3))


def _take(ring, load, store):
    head = load(ring)
    tail, offset, size = struct.unpack_from("<QQQ", ring, TAIL)
    if head == tail:
        return b""
    if not tail < head <= tail + size:
        raise ValueError("perf sample ring overflow")
    # PERF_RECORD_LOST is delivered with a later write. If the task exited
    # with less than one maximum-size event free, a final loss could be silent.
    if size - (head - tail) < 0xffff:
        raise ValueError("perf ring nearly full, cannot rule out dropped samples")
    start = tail % size
    end = start + head - tail
    raw = ring[offset + start:offset + min(end, size)]
    if end > size:
        raw += ring[offset:offset + end - size]
    store(ring, head)
    return raw


class _Collector:
    def __init__(self, rings, atomics, deadline):
        self.rings, self.atomics, self.deadline = rings, atomics, deadline
        self.samples, self.tids, self.execs = Counter(), set(), 0

    def read(self, raw, pid):
        offset = 0
        while offset < len(raw):
            if offset + HEADER.size > len(raw):
                raise ValueError("short perf event header")
            kind, misc, size = HEADER.unpack_from(raw, offset)
            if size < HEADER.size or offset + size > len(raw):
                raise ValueError("incomplete perf event")
            p = offset + HEADER.size
            offset += size
            if kind in (2, 5, 13):
                raise ValueError("lost or throttled perf samples, try a longer interval")
            if kind == 3 and misc & (1 << 13):  # COMM_EXEC
                if p + 8 > offset:
                    raise ValueError("short perf exec record")
                if struct.unpack_from("<I", raw, p)[0] == pid:
                    self.execs += 1
            if kind != 9:
                continue
            if p + SAMPLE.size > offset:
                raise ValueError("short perf sample")
            ip, process, tid, stamp, depth = SAMPLE.unpack_from(raw, p)
            p += SAMPLE.size
            if p + depth * 8 != offset:
                raise ValueError("inconsistent perf callchain length")
            if process != pid or stamp > self.deadline:
                continue
            chain = struct.unpack_from(f"<{depth}Q", raw, p)
            if chain and chain[:2] != (USER, ip):
                raise ValueError("unexpected user callchain")
            # Caller records are return PCs. Move them back inside the call.
            self.samples[(ip, *(pc-1 for pc in chain[2:] if pc))] += 1
            self.tids.add(tid)

    def drain(self, pid):
        for _, ring in self.rings:
            self.read(_take(ring, *self.atomics), pid)

    def watch(self, pid):
        import fcntl
        fd = os.pidfd_open(pid)
        try:
            poll = select.poll()
            poll.register(fd, select.POLLIN)
            while (remaining := self.deadline - time.monotonic_ns()) > 0:
                if poll.poll(min(25, (remaining + 999999) // 1000000)):
                    return
                self.drain(pid)
            for event, _ in self.rings:
                fcntl.ioctl(event, 0x2401)  # PERF_EVENT_IOC_DISABLE
        finally:
            os.close(fd)


def capture(binary, argv, seconds, interval_ms):
    arch = platform.machine()
    if sys.platform != "linux" or arch not in ARCH or not hasattr(os, "pidfd_open"):
        raise ValueError("Linux capture needs x86_64 or aarch64 and pidfd support")
    if not shutil.which("addr2line"):
        raise ValueError("Linux capture needs addr2line")
    if seconds < 1 or not 0 < interval_ms <= ((1 << 63) - 1) // 1_000_000:
        raise ValueError("invalid CPU sampling duration or interval")
    machine, base, ranges = _elf(binary)
    if machine != ARCH[arch][0]:
        raise ValueError("profile target does not match the host architecture")
    with ExitStack() as resources:
        rings = _rings(resources, arch, interval_ms)
        collector = _Collector(rings, _atomics(arch), time.monotonic_ns() + seconds * 1_000_000_000)
        run = sampling.run_child([binary, *argv], binary.parent / "stdout", collect=collector.watch)
        collector.drain(run.pop("pid"))
    if collector.execs != 1:
        raise ValueError("could not confirm a single executable for the measured child")
    if not collector.samples:
        raise ValueError("no user CPU samples, use a longer CPU workload")
    warnings = ["User CPU samples exclude waits, child processes and kernel execution.",
                "Frame-pointer stacks can omit inlined calls and deep callers.",
                sampling.LINUX_RSS]
    return dict(method="linux.perf", unit="cpu_samples", requested_seconds=seconds, interval_ms=interval_ms,
                warnings=warnings, run=run, samples=sum(collector.samples.values()), threads=len(collector.tids),
                **_paths(binary, base, ranges, collector.samples))
