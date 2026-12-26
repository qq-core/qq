#!/usr/bin/env python3
"""Check that par.Shared<T> accepts Sync owning types with stateless close() and rejects !Sync/stateful close."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

POSITIVE_RUN = {
    "shared_regex_and_owned_map_mt": r'''import std/owned_map
import std/par
import std/regex
import std/str
import std/vec

struct Config:
 rx regex.Regex
 weights owned_map.OwnedStrMap<uint>
 scales vec.Vec<int>
 tag str.Buf

Config.close() uses alloc:
 rx.close()
 weights.close()
 scales.close()
 tag.close()

Config.score(line str) uint uses alloc:
 if !rx.is_match(line): return 0
 c = rx.captures(line) else return 0
 k = c.get(1, line) else return 0
 w = weights.get(k) ?? 0
 s = scales.get(0) as uint
 w * s + tag.len

struct Job:
 cfg par.Shared<Config>
 rounds uint

worker(j Job) uint uses alloc sync panic:
 acc = 0
 cfg = j.cfg.as_ref()
 for i..j.rounds:
  acc += cfg.score("item:alpha=10")
  acc += cfg.score("item:beta_long_key_over_16=20")
  acc += cfg.score("nope")
  if i % 8 == 0:
   rep = cfg.rx.replace_all("a=1 b=2", "X")
   acc += rep.len
 acc

main() int uses alloc sync panic:
 rx = regex.compile("item:(\\w+)=(\\d+)") !_: trap()
 weights = owned_map.new<uint>()
 weights.set("alpha", 3)
 weights.set("beta_long_key_over_16", 7)
 scales = vec.new<int>()
 scales.push(2)
 cfg = Config{rx=rx weights=weights scales=scales tag=str.buf_from("ok")}
 sh = par.shared(cfg)
 f1 = par.go(worker, Job{cfg=sh.clone() rounds=64}) !_: trap()
 f2 = par.go(worker, Job{cfg=sh.clone() rounds=64}) !_: trap()
 f3 = par.go(worker, Job{cfg=sh.clone() rounds=64}) !_: trap()
 f4 = par.go(worker, Job{cfg=sh.clone() rounds=64}) !_: trap()
 tot = f1.join() + f2.join() + f3.join() + f4.join()
 // Per round: (3*2+2) + (7*2+2) = 24, plus every 8th round +7 ("a=1 b=2" has no "item:" match -> len 7).
 want_per = 64 * 24 + 8 * 7
 assert(tot == want_per * 4)
 assert(sh.strong_count() == 1)
 0
''',
    "shared_std_owners": r'''import std/box
import std/owned_map
import std/par
import std/regex
import std/str
import std/vec

struct UserOwned:
 buf str.Buf
 nums vec.Vec<int>

UserOwned.close() uses alloc:
 buf.close()
 nums.close()

UserOwned.read() int: (buf.len as int) + nums.get(0)

main() int uses alloc sync panic:
 r = regex.compile("foo[0-9]+") !_: trap()
 sr = par.shared(r)
 assert(sr.as_ref().is_match("xxfoo42"))
 m = owned_map.new<uint>()
 m.set("k", 11)
 sm = par.shared(m)
 assert((sm.as_ref().get("k") ?? 0) == 11)
 v = vec.new<int>()
 v.push(-5)
 sv = par.shared(v)
 assert(sv.as_ref().get(0) == -5)
 sb = par.shared(str.buf_from("hello"))
 assert(sb.as_ref().as_str() == "hello")
 sbx = par.shared(box.new(99 as int))
 assert(sbx.as_ref().get() == 99)
 nv = vec.new<int>()
 nv.push(4)
 su = par.shared(UserOwned{buf=str.buf_from("abc") nums=nv})
 assert(su.as_ref().read() == 7)
 0
''',
}

NEGATIVE_CHECK = {
    "close_uses_state_struct": ("E134", """import std/par
mut g uint = 0
struct S: x uint
S.close() uses state: g += x
main() int uses alloc sync state:
 _ = par.shared(S{x=1})
 0
"""),
    "close_uses_state_enum": ("E134", """import std/par
mut g uint = 0
enum E: A, B
E.close() uses state: g += 1
main() int uses alloc sync state:
 _ = par.shared(E.A)
 0
"""),
    "close_with_cell_field": ("E134", """import std/cell
import std/par
struct S: c cell.Cell<uint>
S.close(): c.set(0)
main() int uses alloc sync:
 _ = par.shared(S{c=cell.new(1 as uint)})
 0
"""),
    "close_with_nosync_field": ("E134", """import std/cell
import std/par
struct S: x uint, _ns cell.NoSync
S.close(): x = 0
main() int uses alloc sync:
 _ = par.shared(S{x=1 _ns=cell.NoSync{}})
 0
"""),
    "shared_mutex_rejected": ("E134", """import std/par
import std/sync
main() int uses alloc sync:
 _ = par.shared(sync.mutex())
 0
"""),
    "shared_cond_rejected": ("E134", """import std/par
import std/sync
main() int uses alloc sync:
 _ = par.shared(sync.cond())
 0
"""),
    "shared_thread_rejected": ("E134", """import std/par
import std/sync
w(x uint): _ = x
main() int uses alloc sync panic:
 th = par.go_void(w, 1) !_: trap()
 _ = par.shared(th)
 0
"""),
    "shared_writeguard_rejected": ("E134", """import std/par
main() int uses alloc sync:
 rw = par.rwlock<uint>(1)
 wg = rw.write()
 _ = par.shared(wg)
 0
"""),
    "shared_box_cell_rejected": ("E134", """import std/box
import std/cell
import std/par
main() int uses alloc sync:
 _ = par.shared(box.new(cell.new(1 as uint)))
 0
"""),
    "shared_owned_map_mut_rejected": ("E114", """import std/owned_map
import std/par
main() int uses alloc sync panic:
 sh = par.shared(owned_map.new<uint>())
 sh.as_ref().set("k", 1)
 0
"""),
    "shared_owned_map_close_rejected": ("E114", """import std/owned_map
import std/par
main() int uses alloc sync panic:
 sh = par.shared(owned_map.new<uint>())
 sh.as_ref().close()
 0
"""),
}


def check(stage0: Path, selfhost: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qq-f190-") as tmp:
        work = Path(tmp)
        env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", QQ_CACHE=str(work / "cache"))
        for name, src in POSITIVE_RUN.items():
            p = work / f"{name}.qq"
            p.write_text(src, encoding="utf-8")
            for cli, flags in ((stage0, ["check", "--json", p.name]), (selfhost, ["check", "--json", p.name])):
                cp = subprocess.run([str(cli), *flags], cwd=work, env=env, capture_output=True, text=True, timeout=20)
                rep = json.loads(cp.stdout)
                assert cp.returncode == 0 and rep["ok"] is True, (cli, name, rep)
            cp = subprocess.run([str(selfhost), "run", "-t", "interp", "--strict-borrows", p.name],
                                cwd=work, env=env, capture_output=True, text=True, timeout=30)
            assert cp.returncode == 0, (name, cp.stdout, cp.stderr)
            cp = subprocess.run([str(selfhost), "run", "-t", "native", p.name],
                                cwd=work, env=env, capture_output=True, text=True, timeout=30)
            assert cp.returncode == 0, (name, cp.stdout, cp.stderr)
        for name, (want_code, src) in NEGATIVE_CHECK.items():
            p = work / f"{name}.qq"
            p.write_text(src, encoding="utf-8")
            for cli in (stage0, selfhost):
                cp = subprocess.run([str(cli), "check", "--json", p.name], cwd=work, env=env,
                                    capture_output=True, text=True, timeout=20)
                rep = json.loads(cp.stdout)
                codes = [e["code"] for e in rep.get("errors", [])]
                assert cp.returncode == 1 and rep["ok"] is False and want_code in codes, (cli, name, want_code, rep)
    print(f"PASS {len(POSITIVE_RUN)} positive shared-close runtime cases and {len(NEGATIVE_CHECK)} negative controls in both compilers")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    check(args.stage0.resolve(), args.selfhost.resolve())
