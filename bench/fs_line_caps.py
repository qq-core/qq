"""Linux line-cap coverage for both a finite file and a live pipe."""
import os
import subprocess
from pathlib import Path


def _bound_address_space() -> None:
    import resource

    budget = 64 << 20
    resource.setrlimit(resource.RLIMIT_AS, (budget, budget))


def check_read_lines(qq: Path, tmp: Path, settings: dict, run) -> None:
    (tmp / "read_lines.qq").write_text(r"""import std/fs
import std/os

main() int uses io alloc:
 mode = os.argv(2)
 cap = if mode == "zero": 0 elif mode == "one": 1 else: 2
 lines = fs.read_lines(os.argv(1), 4_194_304, cap) !limit: return (cap == 2) as int !_ { return 2 }
 if cap != 2 || lines.len() != 2 || lines.get(0) != "header": return 3
 last = lines.get(1)
 if last.len != 4_194_296 || last[0] != 0 || last[last.len-4..] != "tail": return 4
 0
""")
    # Count bytes delivered by the reader without changing any result from the filesystem.
    (tmp / "read_count.c").write_text(r"""#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static size_t bytes_read;
ssize_t __real_read(int fd, void *buf, size_t len);
ssize_t __wrap_read(int fd, void *buf, size_t len) {
    ssize_t n = __real_read(fd, buf, len);
    if (n > 0 && fd > STDERR_FILENO) bytes_read += (size_t)n;
    return n;
}
static void report_reads(void) { fprintf(stderr, "%zu\n", bytes_read); }
__attribute__((constructor)) static void track_reads(void) { atexit(report_reads); }
""")
    binary = tmp / "read_lines"
    run([qq, "build", "--release", "-t", "c11", "-o", "read_lines.c", "read_lines.qq"], tmp, settings)
    run(["cc", "-O1", "read_lines.c", "read_count.c", "-Wl,--wrap=read", "-o", binary], tmp, settings)
    fifo = tmp / "lines-fifo"
    os.mkfifo(fifo)
    for mode, payload in (("zero", b"p"), ("one", b"a\nb")):
        # On Linux, opening both ends lets us provide input and withhold EOF.
        with fifo.open("r+b", buffering=0) as writer:
            if writer.write(payload) != len(payload):
                raise AssertionError(f"short FIFO write for {mode}")
            try:
                subprocess.run(
                    [binary, fifo.name, mode], cwd=tmp, env=settings, check=True, timeout=5,
                    capture_output=True,
                )
            except subprocess.TimeoutExpired as exc:
                raise AssertionError(f"read_lines waited for EOF past the {mode} line cap") from exc

    sparse = tmp / "lines-sparse"
    with sparse.open("wb") as out:
        out.write(b"header\r\n")
        out.seek((4 << 20) - 4)
        out.write(b"tail")
    for mode in ("one", "two"):
        completed = subprocess.run(
            [binary, sparse.name, mode], cwd=tmp, env=settings, check=True, timeout=5,
            preexec_fn=_bound_address_space, capture_output=True,
        )
        read_bytes = int(completed.stderr)
        if mode == "one" and not 0 < read_bytes <= (8 << 10):
            raise AssertionError(f"line-capped reader fetched {read_bytes} bytes")
        if mode == "two" and read_bytes != sparse.stat().st_size:
            raise AssertionError(f"whole-file reader fetched {read_bytes} bytes")
