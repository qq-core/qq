#!/usr/bin/env python3
"""Run parity checks by default, paired timings with --bench, or both with --check --bench."""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__:
    from .query_client import ROOT, same, session, stdio_process
    from .query_edit_cases import check_incremental_adversarial
    from .query_import_cases import (
        check_import_targets, check_link_targets, check_project_changes, check_root_edits,
    )
    from .query_semantic_cases import (
        check_complete, check_cost, check_ref_order, check_sigs, check_specializations, full_ownership,
    )
else:
    from query_client import ROOT, same, session, stdio_process
    from query_edit_cases import check_incremental_adversarial
    from query_import_cases import (
        check_import_targets, check_link_targets, check_project_changes, check_root_edits,
    )
    from query_semantic_cases import (
        check_complete, check_cost, check_ref_order, check_sigs, check_specializations, full_ownership,
    )

ENTRY = "selfhost/src/main.qq"


def check(qq, cwd):
    main = cwd / "main.qq"
    dep = cwd / "helper.qq"
    mf = cwd / "qq.toml"
    # An earlier revision can need local or pending cleanup at the same function ID.
    leaf = "struct Leaf: n uint\nLeaf.close() uses io: print_u(n)\n"
    pending = "g(x Leaf,k uint) Leaf: x\nh() uint!err: 3\n"
    with session(qq, cwd, main.name) as query:
        for body in ("f() uses io: x=Leaf{1}", "f() Leaf: Leaf{1}",
                     pending + "f() Leaf!err uses io: g(Leaf{1},h()?)", pending + "f() Leaf: Leaf{1}"):
            main.write_text(leaf + body + "\n")
            assert same(query, "c", "safety", "cost")["ok"]
        # Two passes diagnose each write once, even when an edit reuses expression IDs.
        for qualifier in ("const ", "", "const "):
            main.write_text(f"f(s {qualifier}[]uint):\n s[0]++\n s[1]=2\n")
            result = same(query, "c")
            assert result["ok"] == (not qualifier)
            if qualifier:
                assert [(d["code"], d["line"]) for d in result["errors"]] == [("E114", 2), ("E114", 3)]
        # Default arguments are present only in the checked tree.
        main.write_text("struct View: src str\nView.inner(n uint=0) str: src\nView.pick() str: self.inner()\n")
        assert same(query, "c", "ownership View.pick")["return_field"] == "src"
        same(query, "x View.pick", "ownership View.pick --full", "s", "ownership View.pick")
    names = ("bytes.Reader.take", "str.buf_with_cap", "gzip_enc.Encoder.write")
    with session(qq, ROOT, "std/csv.qq", *(f"std/{n.split('.')[0]}.qq" for n in names)) as query:
        row = same(query, "ownership Reader.next_row")
        assert row["may_store"] == [{"into": "out", "from": ["self"]}] and not row["return_from"]
        for name in names:
            sig = same(query, "find " + name)["out"][0]["sig"]
            info = full_ownership(query, name, sig)
            if name.endswith("take"):
                assert info["return_field"] == "src" and info["scalar_only"] == ["self"]
            elif name.endswith("cap"):
                assert info["return_owning"] and info["alloc_sites"] == 1
            else:
                assert "alloc" in info["inferred_effects"] and info["alloc_sites"] == 0
    # The last return edit invalidates the checked result without changing AST counts.
    # Rechecking the unchanged import must restore the iterator and its temporary receiver.
    dep.write_text('fresh(b bool) ?str.Buf uses alloc:\n n=0\n'
                   ' for line in str.lines(str.repeat("x",2).as_str()): n+=line.len\n'
                   ' if b: str.buf_with_cap(n) else: none\n')
    with session(qq, cwd, main.name) as query:
        header = ("import helper\nstruct View: src str, n uint\n"
                  "wrap(x str,b bool) ?View: if b: View{x,0} else: none\n"
                  "dup(a *mem.Arena,s str) ?str uses alloc: a.dup(s)\n"
                  "alias<T>(x T) T: x\nView.pick(other str,b bool) str:\n n++\n ")
        for expr, sources in (("src", ["self"]), ("if b: src else: other", ["self", "other"]),
                              ('"literal"', []), ("other", ["other"])):
            main.write_text(header + expr + "\n")
            pick = same(query, "c", "ownership View.pick")
            field = {"return_field": "src"} if expr == "src" else {}
            assert pick == {"ok": True, "name": "main.View.pick", "params": ["self", "other", "b"],
                            "return_owning": False, "return_from": sources, "arena_from": [], "may_mutate": ["self"],
                            "scalar_only": ["self"], **field}
        refs = same(query, "refs str.repeat")["out"]
        assert any(r["file"].endswith("helper.qq") and r["line"] == 3 for r in refs)
        assert query("ownership View.pick") == pick
        assert same(query, "ownership wrap")["return_from"] == ["x"]
        assert same(query, "ownership helper.fresh")["return_owning"]
        assert same(query, "ownership mem.Arena.dup")["arena_from"] == ["self"]
        assert "generic" in same(query, "ownership alias")["err"]
        assert "generic" in same(query, "ownership alias --full")["err"]
        assert not query("ownership View.pick --full extra")["ok"]
        assert not same(query, "ownership unknown")["ok"]
        main.write_text(header.replace("n++", "src=other") + "src\n")
        replaced = same(query, "ownership View.pick")
        assert replaced["may_mutate"] == ["self"] and "scalar_only" not in replaced and "return_field" not in replaced
        assert replaced["may_store"] == [{"into": "self", "from": ["other"]}]
        main.write_text(header + "src\n")
        assert "may_store" not in same(query, "ownership View.pick")
        main.write_text(
            "struct View: src str\n"
            "View.set(s str): src=s\n"
            "store(dst *View,a,b str,flag bool):\n"
            " if flag: dst.set(b)\n"
            " else: dst.src=a\n"
            "swap(a,b *View):\n s=a.src\n a.src=b.src\n b.src=s\n"
            "owned(pool *mem.Arena,dst *View,s str) uses alloc:\n"
            " if v=pool.dup(s): dst.src=v\n"
            "copy(dst *str.Buf,s str) uses alloc: dst.push(s)\n")
        assert same(query, "ownership store")["may_store"] == [{"into": "dst", "from": ["a", "b"]}]
        assert same(query, "ownership swap")["may_store"] == [
            {"into": "a", "from": ["b"]}, {"into": "b", "from": ["a"]}]
        assert same(query, "ownership main.swap")["may_store"] == [
            {"into": "a", "from": ["b"]}, {"into": "b", "from": ["a"]}]
        assert same(query, "ownership owned")["may_store"] == [
            {"into": "dst", "from": ["pool"], "arena_from": ["pool"]}]
        copied = same(query, "ownership copy")
        assert copied["ok"] and "may_store" not in copied, copied
        main.write_text(leaf + "Leaf.take(a Leaf,view const *Leaf,b ?Leaf) Leaf uses io: a\n")
        assert same(query, "ownership Leaf.take")["takes_ownership"] == ["a", "b"]
        main.write_text(leaf + "struct Wrap<T>: value T\n"
                        "take(a Wrap<Leaf>,b Wrap<uint>,p *Leaf,view []Leaf) uses io: _=b.value\n")
        assert same(query, "ownership take")["takes_ownership"] == ["a"]
        # Checking appends default arguments. The signature preserves what the caller wrote.
        main.write_text("band(n uint,lo uint=1,hi uint=100) bool: lo<=n<=hi\n"
                        "edge(n uint=5) uint: n+1\n"
                        "pkg worker(n uint) uint req band(n,hi=edge()) ens band(ret): n\n")
        sig = "pkg worker(n) uint req band(n, hi=edge()) ens band(ret)"
        sigs = same(query, "s")
        assert sig in sigs["out"]
        full_ownership(query, "worker", sig)
        assert query("s") == sigs
        main.write_text("give(b str.Buf,ok bool) str.Buf!empty uses alloc:\n if !ok: fail empty\n b\n")
        info = same(query, "ownership give --full")
        assert info["takes_ownership"] == info["return_from"] == ["b"] and info["return_owning"]
        for kind in ("str", "bytes", "*uint", "const []byte"):
            main.write_text(
                f"struct Cell: v {kind}\n"
                "struct Pair: x,y *Cell\n"
                "Pair.copy(): x.v=y.v\n"
                "transfer(a,b *Cell):\n p=Pair{y=a x=b}\n p.copy()\n"
                f"pick(a,b *Cell) {kind}: Pair{{a b}}.x.v\n")
            transfer = same(query, "ownership transfer")
            assert transfer["may_mutate"] == ["b"]
            assert transfer["may_store"] == [{"into": "b", "from": ["a"]}]
            assert same(query, "ownership pick")["return_from"] == ["a"]
        for body in ("Writer{c s dst=&out}.copy()", "w=Writer{c s dst=&out}\n w.copy()",
                     "p=&out\n w=Writer{dst=p src=s other=c}\n w.copy()"):
            main.write_text("struct Cell: text str\nstruct Writer: other,src,dst *Cell\n"
                            "Writer.copy(): dst.text=src.text\n"
                            f"view(c,s *Cell) Cell:\n out=Cell{{}}\n {body}\n out\n")
            view = same(query, "ownership view")
            assert view["return_from"] == ["s"] and not view["may_mutate"] and "may_store" not in view
        # An invalid caller must not leave the pre-cleanup summary cached.
        main.write_text("struct Guard: buf *str.Buf\nGuard.close() uses alloc: buf.close()\n"
                        "target(p *str.Buf) uses alloc: g=Guard{p}\n"
                        'bad() uses alloc:\n b=str.repeat("x",1)\n s=b.as_str()\n b.reserve(4096)\n _=s.len\n')
        row = same(query, "ownership target --full")
        assert row["ownership_errors"] == 1 and row["may_mutate"] == ["p"]
        assert same(query, "c")["errors"][0]["code"] == "E130"
        main.write_text(header + "missing()\n")
        assert same(query, "ownership View.pick")["errors"]
        args = ",".join(f"s{i}" for i in range(63))
        main.write_text(f"wide({args} str) str: s62\n")
        assert same(query, "ownership wide")["return_from"] == ["s62"]
        main.write_text(f"struct View: src str\nwide({args.rsplit(',', 1)[0]} str,dst *View): dst.src=s61\n")
        assert same(query, "ownership wide")["may_store"] == [{"into": "dst", "from": ["s61"]}]
        main.write_text(leaf + f"wide({args.rsplit(',', 1)[0]} str,last Leaf) Leaf: last\n")
        assert same(query, "ownership wide")["takes_ownership"] == ["last"]
        main.write_text(f"wide({args},s63 str) str: s63\n")
        assert "at most 63" in same(query, "ownership wide")["err"]
    # Ask for safety first after removing a call, a cast and a subscript from the same body.
    with session(qq, cwd, main.name) as query:
        header = "mut g uint=1\nm(x *uint) uint uses mem: 2\nf(p *byte) uint uses mem state: "
        for expr in ("m(p as *uint)+(p[0] as uint)+g", "g"):
            main.write_text(header + "trust { " + expr + " }\n")
            same(query, "safety", "safety")
    # Switch between materialized defaults and the source call, including an invalid revision.
    defaults = "plus(x uint=3) uint: x+1\n"
    with session(qq, cwd, main.name) as query:
        valid, invalid = {}, {}
        for op in ("cost", "c", "safety"):
            main.write_text(defaults + "main(): assert(plus()==4)\n")
            same(query, op, "s", "x main", "c", "safety", "cost", "x plus", expected=valid)
            main.write_text(defaults + "main(): missing(plus())\n")
            assert not same(query, op, "x main", "c", "safety", "cost", expected=invalid)["ok"]
    # Reverse calls and default arguments belong to a single checked revision.
    with session(qq, cwd, main.name) as query:
        main.write_text(defaults + 'main(): assert(plus()==4)\ntest "check": main()\n')
        result = same(query, "impact plus", "x main", "safety", "cost", "impact plus --tests")
        assert [x["name"] for x in result["out"]] == ["check"]
        assert same(query, "impact plus --count")["out"] == 2
        assert same(query, "impact plus --count --tests", "impact plus --tests --count")["out"] == 1
        assert same(query, "impact main --count --tests")["out"] == 1
        assert not same(query, "impact unknown")["ok"]
        for bad in ("impact", "impact plus --bad", "refs", "refs --count", "refs plus --tests"):
            assert not query(bad)["ok"]
        assert same(query, "refs plus", "refs plus --count")["out"] == 1
        main.write_text(defaults + "main(): missing(plus())\n")
        assert not same(query, "c", "impact plus")["ok"]
        assert same(query, "refs plus")["out"][0]["src"] == "main(): missing(plus())"
        main.write_text(defaults + "main(): assert(true)\n")
        assert same(query, "cost", "impact plus --count", "refs plus --count")["out"] == 0
        assert same(query, "impact plus --tests --count")["out"] == 0
        assert same(query, "refs plus")["out"] == []
    # A late edit may change a call target while keeping the same module count.
    leaf_path = cwd / "leaf.qq"
    main.write_text("main(): assert(helper.value()>0)\n")
    dep.write_text("value() uint: leaf.pick()\n")
    with session(qq, cwd, main.name) as query:
        for ret in ("left()", "oops()", "both()", "left()"):
            leaf_path.write_text(f"left() uint: 1\nboth() uint: 2\npick() uint: {ret}\n")
            assert same(query, "x leaf.pick", "c", "cost", "safety")["ok"] == (ret != "oops()")
            if ret != "oops()":
                uses = same(query, "impact leaf.left --count")["out"]
                assert uses == (3 if ret == "left()" else 0)
        dep.write_text("value() uint: 1\n")
        assert not same(query, "c", "impact leaf.left")["ok"]
        dep.write_text("value() uint: leaf.pick()\n")
        assert same(query, "x leaf.pick", "c", "impact leaf.left --count")["out"] == 3
        # The only dependency on the peer is now the range filter.
        main.write_text('test "filtered":\n for i in 1..=3 if i==leaf.pick(): assert(i==1)\n')
        assert same(query, "refs leaf.pick --count")["out"] == 1
        hit, = same(query, "impact leaf.pick --tests")["out"]
        assert (hit["name"], hit["depth"]) == ("filtered", 1)
        result = subprocess.check_output([qq, "map", "--json", main.name], cwd=cwd,
                                         env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=10)
        assert "leaf" in json.loads(result)["mods"][0]["e"]
        # Only the imported callback body changes. The caller and signature stay fixed.
        main.write_text("import std/str\nimport helper\nstruct Handler: cb fn(*str.Buf)\n"
                        "run(p *str.Buf) uint uses alloc:\n cb=helper.touch\n d=cb\n"
                        " h=Handler{d}\n other=h\n other.cb(p)\n p.len\n")
        for closes in (False, True, False):
            body = "p.close()" if closes else 'p.push("x")'
            dep.write_text(f"import std/str\ntouch(p *str.Buf) uses alloc: {body}\n")
            result = same(query, "c")
            assert result["ok"] == (not closes), result
            if closes:
                assert [(d["code"], d["line"]) for d in result["errors"]] == [("E123", 10)]
    leaf_path.unlink()
    dep.unlink()
    original = "answer(n uint=42) uint: n\nmain(): assert(answer()==42)\n"
    main.write_text(original)
    with session(qq, cwd, "main.qq") as query:
        context = same(query, "s", "x answer", "c", "s", "x answer", "x main -b 4",
                       "x answer --bytes 128", "x answer")["out"]
        head, refs = context.split("// refs (1)\n")
        assert refs.startswith("main.qq:2 (main): ")
        for budget in (len(head.encode()) + 4, len(context.encode()) - 1):
            assert same(query, f"x answer -b {budget}")["out"] == head + "...\n"
        assert same(query, f"x answer -b {len(context.encode())}")["out"] == context
        assert "// callees (1)\nanswer(" in same(query, "x main")["out"]
        for line in ("x", "x absent", "", "x main -b 3", "x main -b -8", "c x", "s -b 40", "m"):
            assert not query(line)["ok"], line
        assert query("c")["ok"]
        for bad, code in (("18446744073709551616", "E002"), ("1e9999", "E002"),
                          ("0x1_0000_0000_0000_0000", "E002"), ("0b2", "E002"),
                          ("0o2" + "0" * 21, "E002"), ("0b1" + "0" * 64, "E002"),
                          ('"unterminated', "E003"), ("'é'", "E004"), ("$", "E006"), (r'"\z"', "E007")):
            main.write_text("main():\n _=" + bad + "\n")
            diag = same(query, "c")["errors"][0]
            assert (diag["code"], diag["file"], diag["line"], diag["col"]) == (code, "main.qq", 2, 4), diag
        main.write_text('main() uses alloc:\n use x=f"v={  nope }"\n')
        diag = same(query, "c")["errors"][0]
        assert (diag["line"], diag["col"]) == (2, 15), diag
        main.write_text("main():\n _=18446744073709551615\n _=0xffffffffffffffff\n _=1.7976931348623157e308\n")
        assert same(query, "c")["ok"]
        main.write_bytes(b"// \xff\nmain(): _=1\n")
        assert not same(query, "c")["ok"]
        # A newly added peer matters only when the name is free in this file.
        main.write_text("get(helper str) uint: helper.len\n")
        assert same(query, "c")["ok"]
        dep.write_text("value() uint: broken\n")
        assert same(query, "c")["ok"]
        main.write_text("get(x ?str) uint: if helper=x: helper.len else: helper.value()\n")
        assert not same(query, "c")["ok"]
        dep.write_text("value() uint: 3\n")
        assert same(query, "c")["ok"]
        dep.unlink()
        assert not same(query, "c")["ok"]
        main.write_text("answer(n uint=1) uint: n\nmain(): assert(helper.value()==answer())\n")
        assert not same(query, "c")["ok"]
        dep.write_text("value() uint: 1\n")
        assert same(query, "c")["ok"]
        # Drop the last implicit dependency immediately after a successful cached check.
        dep.unlink()
        assert not same(query, "c")["ok"]
        dep.write_text("value() uint: 1\n")
        assert same(query, "x helper.value", "c")["ok"]
        saved = dep.stat()
        dep.write_text("value() uint: x\n")
        os.utime(dep, ns=(saved.st_atime_ns, saved.st_mtime_ns))
        assert not same(query, "x helper.value", "s", "c", "x main", "c",
                        "s", "x helper.value", "c")["ok"]
        dep.write_text("value(\n")
        assert not same(query, "c")["ok"]
        same(query, "s")
        dep.unlink()
        assert not same(query, "c")["ok"]
        dep.write_text("value() uint: 2\n")
        assert same(query, "x helper.value", "c")["ok"]
        dep.unlink()
        dep.symlink_to(main)
        assert not same(query, "c")["ok"]
        dep.unlink()
        main.write_text(original)
        assert same(query, "c")["ok"]
        main.rename(dep)
        assert not same(query, "c")["ok"]
        main.symlink_to(dep)
        assert not same(query, "c")["ok"]
        main.unlink()
        dep.rename(main)
        assert same(query, "s", "c")["ok"]
    dep.write_text("value() uint: 4\n")
    with session(qq, cwd, "main.qq", "helper.qq") as query:
        same(query, "c", "s", "x value", "x main -b 256")
    with session(qq, cwd) as query:
        assert not query("c")["ok"]
        mf.write_text('entry="main.qq"\n')
        same(query, "c", "s", "x answer")
        mf.write_text('entry="helper.qq"\n')
        same(query, "s", "c", "x value")
        mf.write_text('entry="../other.qq"\n')
        assert not query("c")["ok"]
        mf.write_text('entry="main.qq"\n')
        assert same(query, "c")["ok"]
    stream = b"c\r\n\xff\n" + b" " * 4095 + b"c\n" + b"x" * 10000 + b"\nc"
    batch = subprocess.run([qq, "serve", "main.qq"], cwd=cwd, input=stream, capture_output=True, timeout=15)
    assert batch.returncode == 0 and not batch.stderr, batch.stderr[:500]
    assert [json.loads(line)["ok"] for line in batch.stdout.splitlines()] == [True, False, True, False, True]


def timings(qq, cwd, n):
    shutil.copytree(ROOT / "selfhost", cwd / "selfhost", symlinks=True)
    entry = cwd / ENTRY
    dep = entry.with_name("pstmt.qq")
    original, source = entry.read_bytes(), dep.read_bytes()
    changed = original.replace(b'"wasm"', b'"wasi"', 1)
    # Impact counts distinct callers.
    grown = original.replace(b'"wasm"', b'"wasm" || _is_x64_win(t)', 1)
    signature = original.replace(b'_is_wasm(t str)', b'_is_wasm(t str, strict bool=false)', 1)
    late = source.replace(b"_parse_body(p, 0", b"_parse_body(p, 1", 1)
    # A valid edit and a stale success both return {"ok":true}. Check what actually changed.
    edits = {"edit": (entry, original, changed, "x main._is_wasm -b 256"),
             "edit body": (entry, original, grown, "impact main._is_x64_win --count"),
             "edit signature": (entry, original, signature, "ownership main._is_wasm --full"),
             "edit dep": (dep, source, late, "x pstmt.parse_block -b 2048")}
    unchanged = ("c", "safety", "cost", "cost --fn str.Buf.as_str", "ownership str.Buf.as_str",
                 "find parse decimal", "impact str.Buf.push --count", "refs str.Buf.push --count",
                 "s", "x main -b 256", "x Pool.alloc_bytes -b 1024", "x main -b 16384")
    cases = [(cmd, cmd, None) for cmd in unchanged]
    with session(qq, cwd, ENTRY) as query:
        # Setup uses the persistent process. Fresh checks are paired inside the timed loop.
        assert query("c")["ok"]
        entry.write_bytes(original.replace(b'"wasm"', b"  1234", 1))
        assert query("c")["errors"][0]["code"] == "E116"
        entry.write_bytes(original)
        baseline = query("c")
        assert baseline["ok"]
        for label, (target, before, after, probe) in edits.items():
            assert before != after, f"{label} did not change {target.name}"
            clean = query(probe)
            target.write_bytes(after)
            assert query("c")["ok"]
            result = query(probe)
            assert result["ok"] and result != clean, probe
            target.write_bytes(before)
            assert query("c") == baseline and query(probe) == clean, probe
            edit = target, before, after
            cases.append((label, "c", edit))
            if probe.startswith("x "):
                cases.append((label + " x", probe, edit))

        for cmd, line, edit in cases:
            # Warm the live cache once. Every timed pair checks the fresh answer.
            assert query(line)["ok"]
            live, cold = [], []
            for i in range(n):
                if edit:
                    target, before, after = edit
                    target.write_bytes(before if i % 2 else after)
                out = {}
                # Balance both edit directions against which process runs first.
                first = bool((i // 2 if edit else i) % 2)
                for fresh in (first, not first):
                    start = time.perf_counter_ns()
                    out[fresh] = query(line, fresh)
                    (cold if fresh else live).append(time.perf_counter_ns() - start)
                assert out[True] == out[False] and out[True]["ok"], cmd
            if edit:
                target.write_bytes(before)
            print(json.dumps({"command": cmd, "pairs": n, "live_ns": statistics.median(live),
                              "fresh_ns": statistics.median(cold)}), flush=True)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--bench", action="store_true", help="time paired live and fresh queries with result parity")
    parser.add_argument("--check", action="store_true", help="run the full correctness suite, including with --bench")
    parser.add_argument("-n", type=int, default=9)
    parser.add_argument("-j", "--jobs", type=int, default=min(os.cpu_count() or 1, 8),
                        help="Parallel worker count for correctness checks (default: min(cpu_count, 8))")
    args = parser.parse_args()
    if args.n < 1:
        parser.error("choose at least one pair")
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    qq = args.qq.resolve()
    if args.check or not args.bench:
        # Schedule slowest independent check suites first (LPT).
        checks = (
            check,
            check_incremental_adversarial,
            check_complete,
            check_ref_order,
            check_project_changes,
            check_import_targets,
            check_cost,
            check_root_edits,
            check_specializations,
            check_link_targets,
            check_sigs,
        )
        def _run_one(fn):
            with tempfile.TemporaryDirectory() as tmp:
                fn(qq, Path(tmp))
        if args.jobs <= 1:
            for fn in checks:
                _run_one(fn)
        else:
            with ThreadPoolExecutor(max_workers=min(args.jobs, len(checks))) as pool:
                futs = [pool.submit(_run_one, fn) for fn in checks]
                for fut in futs:
                    fut.result()
        print("session checks passed", flush=True)
    if args.bench:
        with tempfile.TemporaryDirectory() as tmp:
            timings(qq, Path(tmp), args.n)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable query parity checks")
    main()
