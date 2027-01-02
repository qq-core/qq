#!/usr/bin/env python3
"""Check benchmark outputs and peak memory measurements."""

from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from measure import CHECKSUMS, bench_kernel, gnu_time, peak_rss
from suite import PROGS, bench_builds, check_kernel
from suite_v3 import go_builds, main as run_extended


def check_go_builds(root):
    (root / "hello.go").write_text("hello")
    (root / "s5.go").write_text("1930759")
    events = root / "go-runs"

    def compile_go(cmd, cwd, env=None):
        if env is None or env.get("GOFLAGS") != "" or env.get("GOWORK") != "off" or "GODEBUG" in env:
            raise AssertionError("inherited Go settings reached a build")
        if events.exists():
            raise AssertionError("ran a product before all Go builds finished")
        exe = cmd[cmd.index("-o") + 1]
        built.append(exe)
        result = (cwd / cmd[-1]).read_text().splitlines()[-1]
        if len(built) == bad_build:
            result = "wrong"
        exe.write_text('#!/bin/sh\n[ -z "$GODEBUG" ] || exit 1\n'
                       'echo "$0" >> "${0%/*}/go-runs"\n' + f"echo {result}\n")
        exe.chmod(0o755)
        return 1024

    # Two size builds, two warmups, four samples and the RSS build.
    overrides = dict(GOFLAGS="-ldflags=-s", GOWORK="elsewhere", GODEBUG="inittrace=1")
    with patch.dict(os.environ, overrides), patch("suite_v3.run", compile_go), patch("suite_v3.peak_rss", compile_go):
        built, bad_build = [], None
        go_builds(root, runs=2)
        ran = list(map(Path, events.read_text().splitlines()))
        if len(set(built)) != 9 or sorted(ran) != sorted(built):
            raise RuntimeError("expected one check for every Go build")

        # The first large sample is wrong, even though the next one succeeds.
        events.unlink()
        built, bad_build = [], 7
        try:
            go_builds(root, runs=2)
        except RuntimeError:
            return
    raise RuntimeError("accepted an incorrect intermediate Go build")


def check_shared_rounds():
    names = list(PROGS)
    built, seen = {}, []

    def compile_program(cmd, **kwargs):
        if "-o" in cmd:
            source, = (Path(arg) for arg in cmd[1:] if Path(arg).suffix in (".qq", ".c", ".rs", ".go"))
            built[cmd[cmd.index("-o") + 1]] = source
        return SimpleNamespace(stdout="version")

    def group(commands, runs, env):
        # Inspect the actual compiler inputs for the executables entering each round.
        name = names[len(seen)]
        sources = {lang: built[exe].read_text() for lang, (exe,) in commands.items()}
        if runs != 12 or not sources.pop("go", "") or sources != PROGS[name]:
            raise RuntimeError(f"expected one four-language group using the core {name} sources")
        seen.append(name)
        return {key: (1, 1, SimpleNamespace(stdout=CHECKSUMS[name])) for key in commands}

    with (
        patch("sys.argv", ["suite_v3.py", "--only", ",".join(names)]),
        patch("sys.stdout", StringIO()),
        patch("suite_v3.require_tools"),
        patch("suite_v3.check_kernel"),
        patch("suite_v3.run", compile_program),
        patch("measure.bench_group", group),
    ):
        run_extended()
    if seen != names:
        raise RuntimeError(f"missing runtime comparisons: {seen}")


def check_kernel_reports():
    # A possible leak can leave the compiler exit status and the top-level ok flag unchanged.
    clean = dict(ok=True, root_unsafe_blocks=0, root_uses_mem=0, root_extern=0, ownership_errors=0, possible_leaks=0)
    with patch("suite.run") as compiler:
        compiler.return_value.stdout = json.dumps(clean)
        check_kernel("qq", "kernel.qq")
        for key in ("ownership_errors", "possible_leaks"):
            for value in (1, False):
                compiler.return_value.stdout = json.dumps({**clean, key: value})
                try:
                    check_kernel("qq", "kernel.qq")
                except ValueError:
                    continue
                raise RuntimeError(f"accepted {key}={value!r} in kernel safety report")


def check_repeated_builds(root):
    # An incorrect warmup can be overwritten. A missing last build can reuse a prior executable.
    events = root / "events"
    compiler = root / "build.py"
    compiler.write_text("""\
from pathlib import Path
import shutil, sys
events, first, last, output = map(Path, sys.argv[1:])
with events.open("a") as log:
    log.write("B")
marker = output.with_suffix(".seen")
source = last if marker.exists() else first
marker.touch()
if source.is_file():
    shutil.copy(source, output)
""")
    good, bad = root / "good.py", root / "bad.py"
    command = [sys.executable, compiler, events, good, good, root / "valid"]
    bench_builds({"test": command}, "9505040092296301030", runs=1, warmup=1)
    if events.read_text() != "BBRR":
        raise RuntimeError("expected both builds to finish before either output check")
    for first, last, error in ((bad, good, RuntimeError), (good, root / "missing", FileNotFoundError)):
        command = [sys.executable, compiler, events, first, last, root / first.stem]
        try:
            bench_builds({"test": command}, "9505040092296301030", runs=1, warmup=1)
        except error:
            continue
        raise RuntimeError(f"accepted invalid build sequence {first} then {last}")


def main() -> None:
    check_kernel_reports()
    check_shared_rounds()
    with tempfile.TemporaryDirectory(prefix="qq-measure-") as directory:
        root = Path(directory)
        bad = root / "bad.py"
        bad.write_text("#!/usr/bin/env python3\nprint(' 9505040092296301030')\n")
        bad.chmod(0o755)
        try:
            bench_kernel("mix_work", {"bad": str(bad)}, runs=1)
        except AssertionError:
            pass
        else:
            raise RuntimeError("accepted a leading-space checksum")

        good = root / "good.py"
        good.write_text("#!/usr/bin/env python3\nprint('9505040092296301030')\n")
        good.chmod(0o755)
        bench_kernel("mix_work", {"good": str(good)}, runs=1)
        with good.open("a") as code:
            code.write("from pathlib import Path\n"
                       "with Path(__file__).with_name('events').open('a') as out: out.write('R')\n")
        check_repeated_builds(root)
        check_go_builds(root)
    if sys.platform == "linux":
        cmd = [sys.executable, "-IS", "-c", "pass"]
        size = 64 * 1024 * 1024
        held = bytearray(size)
        for offset in range(0, size, 4096):
            held[offset] = 1
        with patch.dict("os.environ", PATH=""):
            if peak_rss(cmd) is not None:
                raise RuntimeError("reported Linux RSS without an independent launcher")
        if gnu_time():
            child_rss = peak_rss(cmd)
            if child_rss is None or child_rss >= size // 2:
                raise RuntimeError(f"parent RSS contaminated child measurement: {child_rss}")
    print("PASS checksum and parent-independent RSS validation")


if __name__ == "__main__":
    main()
