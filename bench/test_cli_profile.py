#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the installed profiler protocol, including replay without any source or target."""

import argparse
import copy
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

from direct_host import unique_fields
from qq_profile import compare, report as sample_report
from test_profile_compare import capture, direct, elf_capture, events_capture
from verify_receipts import KEYS, build_probe, check_receipt_schema, replay_counts

ROOT = Path(__file__).resolve().parents[1]
WORK = r'''import std/fs
import std/io
import std/os

hot(n uint) uint:
 x=1
 for i in 1..n:
  x=(x*390625+i)%2147483647
 x

drive(k uint) uint uses alloc:
 if k==0: return hot(20000000)
 trust:
  p=alloc(37)
  p[0]=k as byte
  p=realloc(p,89)
  assert(p[0]==k as byte)
  free(p)
 drive(k-1)+k

main() int uses io alloc:
 if os.argc()!=4||os.argv(1)!="--help"||os.argv(2)!=""||os.argv(3)!="two words": return 6
 fs.append_all("runs","x") !_: return 7
 use image=fs.read_all("/proc/self/exe") !_: return 8
 fs.write_all("measured.elf",image.as_str()) !_: return 9
 assert(drive(4)>10)
 io.print("same output\n")
 0
'''


def require(condition, detail="unexpected profiler result"):
    if not condition:
        raise AssertionError(detail)


def check(compiler, root):
    tmp = root / "temp dir"
    tmp.mkdir()
    settings = {"QQ_STD": str(ROOT / "std"), "TMPDIR": str(tmp), "PATH": os.pathsep.join(os.get_exec_path())}

    def run(*args, status=0, stdout=subprocess.PIPE):
        proc = subprocess.run([compiler, "profile", *args], stdout=stdout, stderr=subprocess.PIPE, cwd=root,
                              env=settings, timeout=30)
        require(proc.returncode == status, (args, proc.returncode, proc.stderr[:500], (proc.stdout or b"")[:300]))
        return proc

    def result(*args, status=0):
        proc = run(*args, "--json", status=status)
        data = json.loads(proc.stdout)
        if status:
            require(data["ok"] is False and data["err"] and not data.get("hotspots"), data)
        return data

    def write(name, data):
        (root / name).write_text(json.dumps(data) if isinstance(data, dict) else data)
        return name

    def diff(first, second, *flags, status=0):
        return result("--compare", write("a.json", first), write("b.json", second), *flags, status=status)

    help_text = run("--help").stdout
    for arg in [b"--allocations", b"--report", b"--compare", b"--folded", b"--callers-in"]:
        require(arg in help_text, help_text)
    require("--compare" in result("--compare", "one.json", status=2)["err"])
    require("--top" in result("--report", "a.json", "--top", "0", status=2)["err"])
    result("--report", "a.json", "--allocations", status=2)

    saved = write("focused.json", capture(100, False))
    for focus, expected in [("missing", "No definite matches"), ("parse", "Few samples matched --focus (50 of 100)")]:
        warnings = result("--report", saved, "--focus", focus)["warnings"]
        require(any(expected in w for w in warnings), warnings)
    warnings = result("--report", saved, "--focus", "walk")["warnings"]
    require(not any("--focus" in w for w in warnings), warnings)
    scoped = result("--report", saved, "--focus", "parse", "--callers-in", "walk")
    require([(r["id"], r["focus_samples"]) for r in scoped["callers"]] == [("qqf_1", 50)], scoped)
    require(scoped["unattributed_caller_samples"] == 0 and scoped["callers_in"] == "walk", scoped)
    require("--callers-in" in result("--report", saved, "--callers-in", "walk", status=2)["err"])
    result("--compare", saved, saved, "--focus", "parse", "--callers-in", "walk", status=2)

    linux = elf_capture("parse", "a")
    entry, target, gap = "entry@0x20", "parse@0x40", "[unmapped]"
    linux["frames"].update({
        entry: dict(image="qq-profiled", symbol="entry", name="entry", file="src/entry.qq",
                    line=1, image_start=32, image_end=48),
        gap: dict(image="?", symbol=gap, name=gap),
    })
    deep = [gap] * 10 + [entry] + [gap] * 40 + [target]
    linux["stacks"] = [[deep, 7], [[target, target], 2], [[entry, target], 1]]
    linux["leaf_sites"] = [[i, 71, weight] for i, (_, weight) in enumerate(linux["stacks"])]
    saved_linux = write("focused-linux.json", linux)
    scoped = result("--report", saved_linux, "--focus", "parse", "--callers-in", "entry.qq")
    expected = sample_report.rank(linux, 5, "parse", callers_in="entry.qq")
    require(scoped["callers"] == expected["callers"] and scoped["callers"][0]["focus_samples"] == 8, scoped)
    require(scoped["unattributed_caller_samples"] == 2, scoped)
    require("[20 frames omitted]" in scoped["paths"][0]["stack"], scoped)
    require(b"Callers entering focus" in run("--report", saved_linux, "--focus", "parse").stdout)

    # The same recursive source changes position, symbol number, self share and raw count.
    a, b = capture(10, False), capture(20, True)
    mac = copy.deepcopy(a)
    mac["machine"] = "arm64"
    mac["build"].update(target="aarch64", flags=["-t", "aarch64", "--profile", "-O3"], backend_verified=True)
    mac["map_builds"] = []
    mac["frames"] = {"walk": dict(image="qq-profiled", name="walk", symbol="walk",
                                 image_start=64, image_end=80)}
    mac["stacks"], mac["leaf_sites"] = [[["walk"], 10]], [[0, 71, 10]]
    mac["warnings"] = ["Capture warning"]
    replay = result("--report", write("mac-direct.json", mac))
    require(replay["source_samples"] == 0 and replay["self"][0]["name"] == "walk", replay)
    require(replay["warnings"] == mac["warnings"], replay["warnings"])
    require(replay["sites"][0]["image_offset"] == 71, replay)
    unverified = dict(mac, sample_uuid_verified=False)
    comparison = diff(mac, unverified)
    verified = comparison["sample_uuid_verified"]
    require(verified["before"] is True and verified["after"] is False, verified)
    require(comparison == compare.compare(mac, unverified, 5), comparison)
    require(comparison["stdout_equal"] and not any("mapped QQ" in w for w in comparison["warnings"]), comparison)
    shared = copy.deepcopy(mac)
    shared["frames"] = {"shared": dict(image="qq-profiled", name="shared", symbol="shared", alias_count=2)}
    shared["stacks"], shared["leaf_sites"] = [[["shared"], 10]], []
    shared["shared_symbols"] = {"shared": [{"symbol": "one", "file": "invented.qq"}, {"symbol": "two"}]}
    mapped = dict(mac, frames={"qqf_1": dict(image="qq-profiled", name="walk", symbol="qqf_1",
                                                file="invented.qq", line=1)},
                  stacks=[[["qqf_1"], 10]], leaf_sites=[])
    for bad in (dict(mac, machine="x86_64"), dict(mac, map_builds=a["map_builds"]),
                dict(mac, build=dict(mac["build"], backend_verified=False)),
                dict(mac, build={k: v for k, v in mac["build"].items() if k != "backend_verified"}),
                dict(mac, build=dict(mac["build"], flags=["-t", "aarch64", "--release", "-O3"])),
                mapped, dict(mac, pc_lines=[[71, "invented.qq", 1]]), shared):
        result("--report", write("bad-mac-direct.json", bad), status=1)
    changes = diff(a, b)
    require(changes == compare.compare(a, b, 5), changes)
    require(changes["run"]["max_rss_bytes"]["delta"] == -10 and changes["variance"] is None)
    walk, = diff(a, b, "--focus", "walk", "--top", "1")["hotspots"]
    require(walk["inclusive"]["delta_pp"] == 0 and walk["self"]["delta_pp"] == -50)
    # Two C11 symbols at one source location exchange work. Count recursion once per identity.
    twins = copy.deepcopy(a)
    twins["frames"]["qqf_2"] = dict(twins["frames"]["qqf_1"], symbol="qqf_2")
    twins["stacks"] = [[["qqf_1", "qqf_1"], 8], [["qqf_2"], 2]]
    swapped = dict(twins, stacks=[[["qqf_2"], 8], [["qqf_1"], 2]])
    changes = diff(twins, swapped, "--focus", "qqf_1")
    require(changes == compare.compare(twins, swapped, 5, "qqf_1"))
    row, = changes["hotspots"]
    require(row["id"] == "qqf_1" and row["self"] == row["inclusive"] == dict(before=8, after=2, delta=-6, delta_pp=-60))
    # Sharing walk's native address changes attribution even when the recursive stack is unchanged.
    shared = copy.deepcopy(a)
    shared["build"]["artifact_sha256"] = "d"*64
    walk = shared["frames"]["qqf_1"]
    shared["shared_symbols"] = {"qqf_1": [walk, dict(walk, symbol="qqf_9", name="sibling")]}
    shared["frames"]["qqf_1"] = dict(name="shared", symbol="qqf_1", image="qq-profiled", alias_count=2)
    changes = diff(a, shared, "--focus", "walk")
    require(changes == compare.compare(a, shared, 5, "walk"))
    require(changes["possible_shared_samples"] == dict(before=0, after=10, delta=10))
    require(any("after 10 additional samples" in message for message in changes["warnings"]))
    for invalid in (dict(b, interval_ms=2), dict(b, run=dict(b["run"], stdout_sha256="0"*64)),
                    dict(b, build=dict(b["build"], flags=[])), dict(b, samples=21), dict(b, schema="qq.profile.v2")):
        diff(a, invalid, status=1)

    # Unresolved counts use each stack's full weight once, even outside the focus.
    frames = {k: dict(name=k, symbol=k, image="?") for k in ("[unmapped]", "[ambiguous]", "qqf_8", "other")}
    stacks = [[["[unmapped]", "[unmapped]", "other"], 4], [["[ambiguous]"], 2],
              [["qqf_8"], 1], [["other"], 3]]
    for method, expected in (("linux.perf", 7), ("linux.sigprof", 7), ("macos.sample", 1)):
        doc = capture(10, False) if method == "macos.sample" else elf_capture("walk", "a")
        doc.update(method=method, requested_seconds=2, frames=frames, stacks=stacks, leaf_sites=[])
        got = result("--report", write("gaps.json", doc), "--focus", "absent")["unresolved_samples"]
        if got != expected:
            raise AssertionError((method, got, expected))

    for field in ["bounds_proved", "verified_functions"]:
        bad = json.dumps(dict(b, build=dict(b["build"], **{field: 0}))).replace(f'"{field}": 0', f'"{field}": 1e309')
        result("--report", write("bad.json", bad), status=1)
    diff(dict(a, instrument="cache"), dict(b, instrument="parse"), status=1)
    bad = json.dumps(b).replace('"samples": 20', '"samples": 20, "s\\u0061mples": 20')
    result("--report", write("bad.json", bad), status=1)
    result("--report", write("bad.json", dict(b, stacks=[[["unknown"], 20]])), status=1)
    first, second = elf_capture("vec.Vec$u64.push$127", "a"), elf_capture("vec.Vec$u64.push$145", "b")
    require(diff(first, second) == compare.compare(first, second, 5))
    changes = diff(first, second, "--focus", "$145")
    require(changes == compare.compare(first, second, 5, "$145"), changes)
    generic, = changes["hotspots"]
    require(generic["self"]["delta_pp"] == 0 and generic["name"] == "vec.Vec$u64.push")
    first, second = elf_capture("qqf_work", "a"), elf_capture("qqf_work", "b")
    require(diff(first, second)["hotspots"][0]["name"] == "qqf_work")
    # An earlier linker could give a user function the name of an absent runtime helper.
    def check_rows(a, b, expected):
        changes = diff(a, b)
        require(changes == compare.compare(a, b, 5), changes)
        rows = {r["name"]: (r["self"]["before"], r["self"]["after"]) for r in changes["hotspots"]}
        require(rows == expected and len(rows) == len(changes["hotspots"]), (rows, expected))

    def symbol_capture(name, digest, marked=False):
        saved = elf_capture(name, digest)
        frame, = saved["frames"].values()
        del frame["file"], frame["line"]
        if marked:
            frame["runtime"] = True
        return saved

    unknown = "[unresolved or shared]"
    for label in ("__qq_rt_memmove", "__qq_rt_realloc", "__qq_rt_read", "__qq_rt_write",
                  "__qq_rt_clock_ns", "__qq_rt_clock_ms", "__qq_rt_deadline", "__qq_rt_arg",
                  "__qq_rt_args_len", "__qq_rt$print_u", "__qq_rt$print_i"):
        old = symbol_capture(label, "a")
        marked = symbol_capture(label, "b", True)
        check_rows(old, symbol_capture(label, "b"), {unknown: (10, 10)})
        check_rows(old, marked, {unknown: (10, 0), label: (0, 10)})
        check_rows(symbol_capture(label, "a", True), marked, {label: (10, 10)})
    helper = "__qq_rt_arg"
    first = symbol_capture(helper, "a")
    check_rows(first, symbol_capture(helper, "a", True), {helper: (10, 10)})
    second = elf_capture(helper, "b")
    check_rows(first, second, {unknown: (10, 0), helper: (0, 10)})

    def reject(bad):
        diff(first, bad, status=1)
        try:
            compare.compare(first, bad, 5)
        except ValueError:
            return
        raise AssertionError(bad)

    for name in ("__qq_rt_other", "__qq_rt_arg$7", "__qq_rt$print_f"):
        reject(symbol_capture(name, "b", True))
    for change in (dict(runtime=1), dict(alias_count=2), dict(symbol="other"), dict(image_start=63),
                   dict(file="user.qq", line=1)):
        bad = symbol_capture(helper, "b", True)
        frame, = bad["frames"].values()
        frame.update(change)
        reject(bad)
    incomplete = symbol_capture(helper, "b")
    row, = incomplete["frames"].values()
    del row["image_start"], row["image_end"], incomplete["leaf_sites"]
    check_rows(first, incomplete, {unknown: (10, 10)})
    row["runtime"] = True
    reject(incomplete)
    inclusive = events_capture(False)
    text = run("--report", write("events.json", inclusive)).stdout
    require(b"inclusive bytes" in text and b"2   0   0   0   16" in text, text)
    result("--report", "events.json", "--focus", "walk", "--callers-in", "entry", status=1)
    updated = copy.deepcopy(inclusive)
    updated["build"]["clang_sha256"] = "b"*64
    require(diff(inclusive, updated) == compare.compare(inclusive, updated, 5))
    # The two helpers have identical source coordinates and exchange bytes without changing the total.
    def helpers(x, y):
        return direct(("qqf_11", "work.<lambda@37:2>", 37, 2, 1, x), ("qqf_22", "work.<lambda@37:2>", 37, 2, 5, y))

    first, second = helpers(64, 16), helpers(16, 64)
    changes = diff(first, second, "--focus", "qqf_11")
    require(changes == compare.compare(first, second, 5, "qqf_11"))
    row, = changes["hotspots"]
    require(row["id"] == "qqf_11" and row["requested_bytes"] == dict(before=64, after=16, delta=-48))
    require(changes["allocations"]["requested_bytes"]["delta"] == 0)
    high = direct(("qqf_1", "parse", 3, 2, 1, 2**64-1))
    low = direct(("qqf_9", "parse", 4, 2, 1, 0), digest="b")
    for first, second in [(high, low), (low, high)]:
        require(diff(first, second) == compare.compare(first, second, 5))
    diff(low, direct(("qqf_9", "parse", 4, 2, 1, 0), machine="aarch64"), status=1)
    # Two functions exchange alloc and realloc. Calls, sizes and global totals stay the same.
    start = direct(("qqf_1", "cache", 3, 2, 1, 16), ("qqf_2", "parse", 4, 2, 1, 16),
                   ("qqf_3", "append", 5, 2, 1, 16))
    end = copy.deepcopy(start)
    for recording, key in [(start, "qqf_1"), (end, "qqf_2")]:
        recording["records"][key].update(alloc_calls=0, realloc_calls=1)
        recording["allocations"].update(alloc_calls=2, realloc_calls=1)
    require(diff(start, end) == compare.compare(start, end, 5))
    require([r["name"] for r in diff(start, end, "--top", "2")["hotspots"]] == ["cache", "parse"])
    rows = run("--compare", "a.json", "b.json").stdout
    require(b"+0   +1   -1   +0   cache" in rows and b"+0   -1   +1   +0   parse" in rows, rows)
    # Later batches displace the initial leaders, with ties across the cutoff.
    def batch(sizes):
        return direct(*[(f"qqf_{i}", f"row{i}", i+1, 1, 1, n) for i, n in enumerate(sizes)])

    start, end = batch([1]*11), batch([3, 1, 1, 4, 8, 9, 1, 11, 12, 12, 12])
    for top in [1, 2, 5, 2**64-1]:
        require(diff(start, end, "--top", str(top)) == compare.compare(start, end, top))
    require(not diff(start, end, "--focus", "absent")["hotspots"])
    high["records"]["qqf_1"]["requested_bytes"] -= 1
    diff(low, high, "--focus", "absent", status=1)
    if sys.platform == "linux" and Path("/dev/full").exists():
        with open("/dev/full", "wb") as full:
            require(run("--report", "events.json", status=1, stdout=full).stderr)
    if sys.platform != "linux" or platform.machine() not in ("x86_64", "aarch64", "arm64"):
        return

    host = "x86_64-linux" if platform.machine() == "x86_64" else "aarch64-linux"
    probe = build_probe(compiler, ROOT, root, settings, direct=True, target=host)

    def recorded(path):
        # The profiler removes its private executable. Replay verification on the child's copy.
        profile = json.loads(path.read_bytes(), object_pairs_hook=unique_fields)
        image = root / "measured.elf"
        receipt = {key: profile["build"][key] for key in KEYS}
        check_receipt_schema(receipt, image, host, True)
        replay_counts(probe, host, image, receipt)
        image.unlink()
        return profile

    marker, saved = root / "runs", root / "cpu.json"
    args = ["work.qq", "--", "--help", "", "two words"]
    write("work.qq", WORK)
    run("--save", "cpu.json", "--folded", "./cpu.json", *args, status=2)
    run("--save", "work.qq", *args, status=2)
    require(not marker.exists() and not saved.exists())
    report = json.loads(run("--json", "--save", "cpu.json", *args).stdout)
    require(marker.read_bytes() == b"x")
    raw = recorded(saved)
    require(raw["method"] == "linux.sigprof" and raw["samples"] == sum(n for _, n in raw["stacks"]))
    run_data = raw["run"]
    require(run_data["stdout_sha256"] == hashlib.sha256(b"same output\n").hexdigest())
    require(run_data["elapsed_ns"] > 0 and run_data["user_ns"] + run_data["system_ns"] > 0)
    require(run_data["max_rss_bytes"] >= 0 and report["self"][0]["name"] == "hot")
    require(any(site["file"] == "work.qq" and site["line"] == 8 for site in report["sites"]))
    (root / "work.qq").unlink()
    replay = result("--report", "cpu.json", "--focus", "drive", "--top", "1", "--folded", "out.folded")
    lines = (root / "out.folded").read_text().splitlines()
    require(any(line.count("drive") >= 2 and "hot" in line for line in lines), lines)
    require(replay["matched_samples"] == sum(int(line.rsplit(" ", 1)[1]) for line in lines))
    require(replay["matched_samples"] == replay["inclusive"][0]["inclusive_samples"])
    require(marker.read_bytes() == b"x")
    for field in ["leaf_sites", "pc_lines"]:
        damaged = copy.deepcopy(raw)
        damaged[field].append(damaged[field][0])
        result("--report", write("bad.json", damaged), status=1)

    for name, size in [("before", 37), ("after", 41)]:
        write("work.qq", WORK.replace("alloc(37)", f"alloc({size})"))
        proc = run("--json", "--allocations", "--save", name, "--focus", "work.drive", *args)
        data = json.loads(proc.stdout)
        require(data["totals"] == dict(calls=5, alloc_calls=4, realloc_calls=4, requested_bytes=4*(size+89)), data)
        require("inclusive_requested_bytes" not in data)
        rows = recorded(root / name)["records"].values()
        require(all(not (row["file"] or "").startswith("/") for row in rows))
    require(marker.read_bytes() == b"xxx")
    result("--report", "after", "--folded", "unused", status=1)
    require(not (root / "unused").exists())
    changes = result("--compare", "before", "after", "--focus", "work.drive")
    require(changes["allocations"]["requested_bytes"]["delta"] == 16)
    require(changes["hotspots"][0]["requested_bytes"]["delta"] == 16 and changes["samples"] is None)

    # The helper has no frame pointer or source row. Its caller must remain visible.
    # A user declaration with the same spelling still needs its own symbol and line.
    buffers = """copy(n uint) uint:
 src byte[32768]
 dst byte[32768]
 total=0
 for i..n:
  src[0]=i as byte
  dst=src
  total+=dst[0] as uint
 total

__qq_rt_memmove(n uint) uint:
 total=0
 for _..4: total+=copy(n)
 total

main() uses io: print_u(__qq_rt_memmove(8192))
"""
    # Exercise the AArch64 recording wrappers even on an x86 host.
    test = ROOT / "selfhost/src/prof_a64_test.qq"
    subprocess.run([compiler, "test", "-t", host, "--release", "--verify-output", "--no-cache", test],
                   cwd=root, env=settings, check=True, timeout=90)
    result("--save", "buffers.json", write("buffers.qq", buffers))
    data = json.loads((root / "buffers.json").read_bytes())
    picked = 0
    for index, (path, weight) in enumerate(data["stacks"]):
        frames = [data["frames"][k] for k in path]
        leaf = frames[-1]
        if leaf["name"] != "__qq_rt_memmove":
            continue
        if leaf.get("runtime") is not True or "file" in leaf or frames[-2]["name"] != "copy":
            raise AssertionError(frames)
        if not frames[-3]["name"].startswith("__qq_rt_memmove$") or frames[-3]["file"] != "buffers.qq":
            raise AssertionError(frames)
        if sum(n for i, _, n in data["leaf_sites"] if i == index) != weight:
            raise AssertionError((index, weight, data["leaf_sites"]))
        picked += weight
    focused = result("--report", "buffers.json", "--focus", "copy")["matched_samples"]
    if not 0 < picked <= focused:
        raise AssertionError((picked, focused))

    # Either helper can disappear into drive. Every request still belongs to one emitted caller.
    inline = """reserve(n uint) uses alloc: trust { free(alloc(n)) }
grow(n uint) uses alloc: trust { free(realloc(alloc(n),n+10)) }

drive(n uint) uses alloc:
 for i..n:
  reserve(37+(i&3))
  grow(70+(i&3))

main() int uses io alloc:
 drive(4096)
 print_u(4096)
 0
"""
    counted = result("--allocations", write("inline.qq", inline))
    totals = counted["totals"]
    require((totals["alloc_calls"], totals["realloc_calls"], totals["requested_bytes"]) == (8192, 4096, 784384))
    require(sum(row["requested_bytes"] for row in counted["requested_bytes"]) == 784384)

    # A program that exits from a function must still flush the same records and preserve its status.
    early = WORK.replace(" 0\n", " os.exit(0)\n 0\n")
    for flags in [[], ["--allocations"]]:
        data = json.loads(run("--json", *flags, write("work.qq", early), *args[1:]).stdout)
        require(data["run"]["stdout_sha256"] == run_data["stdout_sha256"])
        if flags:
            require(data["totals"]["requested_bytes"] >= 504)
        else:
            require(data["self"][0]["name"] == "hot")
    failing = write("work.qq", early.replace("os.exit(0)", "os.exit(23)"))
    failure = run("--json", "--save", "failed", "--allocations", failing, *args[1:], status=1)
    require(b"exit 23" in failure.stderr and not (root / "failed").exists())
    for code in (0, 8):
        write("conflict.qq", 'import std/fs\nmain() int uses io alloc:\n'
              f' fs.write_atomic("child{code}", "child result") !_: return 1\n {code}\n')
        result("--save", f"child{code}", "--allocations", "conflict.qq", status=1)
        require((root / f"child{code}").read_bytes() == b"child result")
    result("--save", "failed", "--allocations", write("fail.qq", "main() int: 31\n"), status=1)
    require(not (root / "failed").exists() and not list(tmp.iterdir()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    with tempfile.TemporaryDirectory(prefix="qq-profile-") as directory:
        check(parser.parse_args().qq.resolve(), Path(directory))
    print("CLI profile checks passed")
