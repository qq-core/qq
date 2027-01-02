#!/usr/bin/env python3
"""Check E134 call sites, shared-read reasons and repairs."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
ZONE = """import std/cell
import std/owned_map
import std/par
struct Zone: idx cell.Cell<uint>
"""
MAIN = "main() int uses alloc sync:\n"
SHARED = "par.shared(Zone{idx=cell.new<uint>(0)})"
LOCK_HINT = " (use par.shared_lock and read via .with)"
STATE_ERR = "'Stateful' has a 'close()' method with 'uses state' and cannot run across threads (synchronize global state with atomics or a mutex)"


def sync_error(ty, field=""):
    path = f" in field '{field}'" if field else ""
    return f"'{ty}'{path} does not support shared reads (requires Sync)"


MAP_ERROR = sync_error("Cell<uint>", "idx")
CELL_ERROR = sync_error("Cell<uint>")
INNER_ERROR = sync_error("Cell<uint>", "inner")
BOX = "struct Box: inner par.Shared<cell.Cell<uint>>\n"
SHARE_BOX = " use b=par.shared(Box{inner=s})\n _=b.strong_count()\n"
FUTURE_ERROR = "'Future<Note>' requires a Send result type. Field 'title' has type 'str'."
CASES = {
    "handled_calls": ("""struct Note: title str
make() Note: Note{"hello"}
!submit() uses alloc sync:
 use a=par.spawn(make) !thread: par.spawn(make)?
 use b=par.spawn(make)?
 _=&a
 _=&b
""", [(8, 8, FUTURE_ERROR), (8, 33, FUTURE_ERROR), (9, 8, FUTURE_ERROR)]),
    "bindings": (MAIN + f" a={SHARED}\n use b={SHARED}\n _=a.as_ref().idx.get()+b.as_ref().idx.get()\n 0\n",
                 [(6, 4, MAP_ERROR + LOCK_HINT), (7, 8, MAP_ERROR + LOCK_HINT)]),
    "stateful_closure": ("mut observed uint=0\nsend(n uint) uses alloc sync:\n f=move || { observed+n }\n"
                         " s=par.shared_lock(f)\n _=s\n",
                         [(8, 4, "owned closure with 'uses state' cannot run across threads")]),
    "typed_optional": (MAIN + f" s ?par.Shared<Zone> = {SHARED}\n _=s\n 0\n", [(6, 24, MAP_ERROR + LOCK_HINT)]),
    "record": ("struct Box: s par.Shared<Zone>\n"
               "read(s par.Shared<Zone>) uint uses alloc sync:\n"
               " use b=Box{s=s}\n b.s.as_ref().idx.get()\n",
               [(6, 1, MAP_ERROR), (7, 8, sync_error("Cell<uint>", "s.idx"))]),
    "non_send": ("struct Borrowed: p *uint\n" + MAIN + " n=1\n s=par.shared(Borrowed{p=&n})\n _=s\n 0\n",
                 [(8, 4, "'Shared<Borrowed>' requires a Send element type. Field 'p' has type '*uint'.")]),
    "stateful_drop": ("mut count uint=0\nstruct Stateful: n uint\nStateful.close() uses state: count+=n\n"
                      "main() int uses alloc state sync:\n s=par.shared(Stateful{n=1})\n _=s\n 0\n",
                      [(9, 4, STATE_ERR)]),
    "nosync_handle": ("struct Job: n uint, ns cell.NoSync\nJob.close(): _=self.n\nstruct Box: task Job\n" + MAIN
                      + " a=par.shared(Job{n=1 ns=cell.NoSync{}})\n b=par.shared(Box{task=Job{n=1 ns=cell.NoSync{}}})\n _=a\n _=b\n 0\n",
                      [(9, 4, sync_error("NoSync", "ns") + LOCK_HINT),
                       (10, 4, sync_error("NoSync", "task.ns") + LOCK_HINT)]),
    "optional_field": ("struct Box<T>: options ?T\n" + MAIN
                       + " s=par.shared(Box<Zone>{options=Zone{idx=cell.new<uint>(0)}})\n _=s\n 0\n",
                       [(7, 4, sync_error("Cell<uint>", "options.idx") + LOCK_HINT)]),
    "vector_field": ("struct Box: rows Vec<Zone>\n" + MAIN
                     + " s=par.shared(Box{rows=vec.new<Zone>()})\n _=s\n 0\n",
                     [(7, 4, sync_error("Cell<uint>", "rows[].idx") + LOCK_HINT)]),
    "vector_root": ("share(zones Vec<Zone>) uses alloc sync:\n use s=par.shared(zones)\n _=s.strong_count()\n",
                    [(6, 8, MAP_ERROR + LOCK_HINT)]),
    "vector_cell": ("share(rows Vec<cell.Cell<uint>>) uses alloc sync:\n use s=par.shared(rows)\n _=s.strong_count()\n",
                    [(6, 8, CELL_ERROR + LOCK_HINT)]),
    "array_field": ("struct Item: len cell.Cell<uint>\nstruct Grid: rows Vec<Item[2]>\n"
                    "share(grid Grid) uses alloc sync:\n use s=par.shared(grid)\n _=s.strong_count()\n",
                    [(8, 8, sync_error("Cell<uint>", "rows[][].len") + LOCK_HINT)]),
    "slice_field": ("struct Item: len cell.Cell<uint>\nstruct Grid: rows []par.Shared<Item[2]>\n"
                    "read(grid Grid): _=grid.rows.len\n",
                    [(7, 1, sync_error("Cell<uint>", "rows[][].len"))]),
    "tuple_field": (MAIN + " s=par.shared((1, Zone{idx=cell.new<uint>(0)}))\n _=s\n 0\n",
                    [(6, 4, sync_error("Cell<uint>") + LOCK_HINT)]),
    "cell_field": ("struct Options: counter cell.Cell<uint>\nstruct Box: options Options\n" + MAIN
                   + " s=par.shared(Box{options=Options{counter=cell.new<uint>(0)}})\n _=s\n 0\n",
                   [(8, 4, sync_error("Cell<uint>", "options.counter") + LOCK_HINT)]),
    "mixed_lock": ("struct Box:\n locked par.SharedLock<Zone>\n active Zone\n" + MAIN
                   + " s=par.shared(Box{locked=par.shared_lock(Zone{idx=cell.new<uint>(0)}) active=Zone{idx=cell.new<uint>(0)}})\n _=s\n 0\n",
                   [(9, 4, sync_error("Cell<uint>", "active.idx") + LOCK_HINT)]),
    "shared_lock_send_order": ("""import std/vec
main() uses alloc sync:
 lock=par.shared_lock("protected")
 values=lock.with_mut(|p|vec.filled(1,*p))
 assert(values.len==1)
""", [(7, 7, "'SharedLock<str>' requires a Send element type"),
      (8, 9, "'par.with_mut' requires a Send type argument, got 'str'")]),
    "nested_share_cleanup": (BOX + "read(s par.Shared<cell.Cell<uint>>) uses alloc sync:\n" + SHARE_BOX,
                             [(6, 1, CELL_ERROR), (7, 8, INNER_ERROR), (7, 19, INNER_ERROR), (7, 2, INNER_ERROR)]),
    "sdk_only_cleanup": (BOX + "read(s par.Shared<cell.Cell<uint>>) uses alloc sync mem:\n" + SHARE_BOX,
                         [(7, 2, INNER_ERROR)]),
    "vector_operations": (BOX + "read(s par.Shared<cell.Cell<uint>>) uses alloc sync:\n"
                          " use b=vec.new<Box>()\n b.push(Box{inner=s})\n",
                          [(6, 1, CELL_ERROR), (7, 8, INNER_ERROR), (8, 9, INNER_ERROR),
                           (7, 2, INNER_ERROR), (8, 2, INNER_ERROR)]),
    "explicit_cleanup": (BOX + "read(s par.Shared<cell.Cell<uint>>) uses alloc sync mem:\n"
                         " b=par.shared(Box{inner=s})\n b.close()\n",
                         [(8, 2, INNER_ERROR)]),
    "slice_cleanup": ("struct Box: child []par.Shared<cell.Cell<uint>>\n"
                      "read(item Box) uses alloc sync mem:\n b=par.shared_lock(item)\n b.close()\n",
                      [(8, 2, sync_error("Cell<uint>", "child[]"))]),
    "locked_cleanup": (BOX + "read(s par.Shared<cell.Cell<uint>>) uses alloc sync mem:\n"
                       " b=par.shared_lock(Box{inner=s})\n b.close()\n", [(8, 2, INNER_ERROR)]),
    "oneshot_cleanup": (BOX + "read() uses alloc sync:\n use b=par.oneshot<Box>()\n", [(7, 8, INNER_ERROR)]),
    "independent_cleanup": (BOX + BOX.replace("Box", "Other")
                            + "source(s par.Shared<cell.Cell<uint>>) uses alloc sync:\n" + SHARE_BOX
                            + "cleanup(s par.Shared<cell.Cell<uint>>) uses alloc sync mem:\n"
                            + SHARE_BOX.replace("Box", "Other"),
                            [(7, 1, CELL_ERROR), (8, 8, INNER_ERROR), (8, 19, INNER_ERROR),
                             (8, 2, INNER_ERROR), (11, 2, INNER_ERROR)]),
}
LOCKED = {
    "locked_repair": """main() int uses alloc sync panic:
 s=par.shared_lock(Zone{idx=cell.new<uint>(0)})
 assert(s.with<uint>(|z| z.idx.get())==0)
 0
""",
    "nested_lock": """struct Box: wrapped par.SharedLock<Zone>
main() int uses alloc sync panic:
 s=par.shared(Box{wrapped=par.shared_lock(Zone{idx=cell.new<uint>(0)})})
 copy=s.as_ref().wrapped.clone()
 assert(copy.with<uint>(|z| z.idx.get())==0)
 0
""",
    "shared_owned_map": """struct MapZone: idx owned_map.OwnedStrMap<uint>
main() int uses alloc sync panic:
 m=owned_map.new<uint>()
 m.set("ok",7)
 s=par.shared(MapZone{idx=m})
 assert((s.as_ref().idx.get("ok")??0)==7)
 0
""",
    "shared_stateless_close": """struct Job: n uint
Job.close(): _=self.n
main() int uses alloc sync panic:
 s=par.shared(Job{n=5})
 assert(s.as_ref().n==5)
 0
""",
}


def run(stage0: Path, selfhost: Path) -> None:
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq-e134-") as tmp:
        def check(cli, file, *flags):
            return subprocess.run([cli, "check", "--no-cache", *flags, file.name], cwd=tmp, env=env,
                                  capture_output=True, text=True, timeout=15)

        cases = CASES | map_order_cases()
        for name, (src, sites) in cases.items():
            file = Path(tmp) / (name + ".qq")
            file.write_text(ZONE + src, encoding="utf-8")
            for cli in (stage0, selfhost):
                cp = check(cli, file, "--json")
                report = json.loads(cp.stdout)
                rows = [(e["code"], e["file"], e["line"], e["col"], e["msg"]) for e in report["errors"]]
                expected = [("E134", file.name, line, col, message) for line, col, message in sites]
                if cp.returncode != 1 or report["ok"] is not False or rows != expected:
                    raise AssertionError((cli, report, expected))
                plain = check(cli, file)
                headlines = [line for line in plain.stderr.splitlines() if ": error[" in line]
                expected_plain = [f"{file.name}:{line}:{col}: error[E134]: {message}" for line, col, message in sites]
                if plain.returncode != 1 or headlines != expected_plain:
                    raise AssertionError((cli, plain.stderr, expected_plain))
                compact = check(cli, file, "--compact")
                if len(sites) > 1:
                    expected_compact = [file.name] + [f" {line}:{col} E134 {message}" for line, col, message in sites]
                else:
                    expected_compact = [f"{file.name}:{line}:{col} E134 {message}" for line, col, message in sites]
                if compact.returncode != 1 or compact.stdout.splitlines() != expected_compact:
                    raise AssertionError((cli, compact.stdout, expected_compact))
        # A plain local's implicit cleanup can lack a common instantiation site.
        file = Path(tmp) / "implicit_cleanup.qq"
        file.write_text(ZONE + BOX + "read(s par.Shared<cell.Cell<uint>>) uses alloc sync mem:\n"
                        + SHARE_BOX.replace(" use ", " "), encoding="utf-8")
        for cli in (stage0, selfhost):
            cp = check(cli, file, "--json")
            report = json.loads(cp.stdout)
            rows = [(e["code"], e["file"], e["msg"]) for e in report["errors"]]
            if cp.returncode != 1 or rows != [("E134", "std/mem.qq", INNER_ERROR)] * 3:
                raise AssertionError((cli, report))

        for name, src in LOCKED.items():
            file = Path(tmp) / (name + ".qq")
            file.write_text(ZONE + src, encoding="utf-8")
            for cli, flags in ((stage0, []), (selfhost, ["--strict-borrows"])):
                cp = subprocess.run([cli, "run", "-t", "interp", *flags, file.name], cwd=tmp, env=env,
                                    capture_output=True, text=True, timeout=15)
                if cp.returncode != 0:
                    raise AssertionError((cli, cp.stdout, cp.stderr))
        channels = check_channel_constructor_origins(check, tmp, stage0, selfhost)
    print(f"PASS {len(cases) + channels + 1} E134 diagnostic cases and {len(LOCKED)} locked controls in both compilers")


def map_order_cases():
    map_send = """import std/sync
struct Input: request str
struct Output: response str
work(input Input) Output: Output{response="done"}
submit(p const *sync.Pool, src const []Input, dst []Output) uses sync:
 par.map(p,src,dst,work)
"""
    map_sync = """import std/sync
mut completed uint=0
struct Input: id uint, marker cell.NoSync
struct Output: response uint
Output.close() uses state: completed+=response
work(input Input) Output: Output{response=1}
submit(p const *sync.Pool, src const []Input, dst []Output) uses sync state:
 par.map(p,src,dst,work)
"""
    send = "'par.map' requires a Send type argument, got"
    cases = (
        ("map_send", map_send, f"{send} 'Input'. Field 'request' has type 'str'."),
        ("map_result_send", map_send.replace("request str", "request uint"),
         f"{send} 'Output'. Field 'response' has type 'str'."),
        ("map_sync", map_sync, sync_error("NoSync", "marker")),
    )
    return {name: (src, [((ZONE + src).count("\n"), 2, message)]) for name, src, message in cases}


def check_channel_constructor_origins(check, tmp, stage0, selfhost):
    header = "import std/sync\nstruct Request: topic str\nstruct Job: id uint, request Request\n"
    start = "start() uses alloc sync panic:\n use ch=sync.chan<Job>(1)\n _=&ch\n"
    quiet = "quiet() uses alloc sync panic:\n trust { use ch=sync.chan<Job>(1); _=&ch }\n"
    field = "'Chan<Job>' requires a Send element type. Field 'request.topic' has type 'str'."
    generic = "non-Send value transferred across thread boundary"
    sdk = [(n, col, generic) for n, line in enumerate((ROOT / "std" / "sync.qq").read_text().splitlines(), 1)
           for prefix, col in (("chan<T>(", 1), (" Chan<T>{", 2)) if line.startswith(prefix)]
    if len(sdk) != 2:
        raise AssertionError(f"Could not find the channel signature and return literal: {sdk}")
    other_instance = "struct Alt: name str\n" + start + quiet.replace("<Job>", "<Alt>")
    cases = (
        ("direct", start, [(5, 9, field)], []),
        ("two_callers", start + start.replace("start()", "again()"), [(5, 9, field), (8, 9, field)], []),
        ("no_reported_call", quiet, [], sdk),
        ("reference", "ref() uses alloc sync:\n g=sync.chan<Job>\n _=g\n", [(5, 4, generic)], sdk),
        ("independent_signature", start + "other(q *sync.Chan<Job>): _=q\n", [(5, 9, field), (7, 1, generic)], []),
        ("different_instance", other_instance, [(6, 9, field)], sdk),
        ("namesake", "chan<T>(val T) T: val\nkeep(job Job) Job: chan(job)\n", [], []),
        ("sendable", start.replace("<Job>", "<uint>"), [], []),
    )
    for name, body, written, internal in cases:
        file = Path(tmp) / f"channel_{name}.qq"
        file.write_text(header + body, encoding="utf-8")
        expected = [("E134", file.name, *row) for row in written] + [("E134", "std/sync.qq", *row) for row in internal]
        reports = []
        for cli in (stage0, selfhost):
            cp = check(cli, file, "--json", "--safety-cfg-cutover")
            report = json.loads(cp.stdout)
            rows = [(e["code"], e["file"], e["line"], e["col"], e["msg"]) for e in report.get("errors", [])]
            coverage = report["safety_cfg_cutover"]
            if cp.returncode != int(bool(expected)) or cp.stderr or report["ok"] != (not expected) or rows != expected:
                raise AssertionError((cli, name, rows, expected, cp.stderr))
            if not coverage["complete"] or coverage["legacy_safety_runs"] != 0:
                raise AssertionError((cli, name, coverage))
            reports.append(report)
        if reports[0] != reports[1]:
            raise AssertionError((name, reports))
    return len(cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    run(args.stage0.resolve(), args.selfhost.resolve())
