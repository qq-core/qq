#!/usr/bin/env python3
"""Cross-check safety summaries against standalone checks, audit, verify and live edits."""
import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from query_session import ROOT, same, session
from safety_report_diagnostics import check_diagnostic_sites

UNRESOLVED = ("root_unresolved_obligations", "std_unresolved_obligations", "dependency_unresolved_obligations")
OWNER = """struct Handle: n uint, text str
Handle.close(): n=0
f():
 x=Handle{1,"v"}
"""
MEM = """mut G uint=0
readp(p *uint) uint uses mem state:
 G=load(p)
 G
count(p *uint) uint uses state: trust {readp(p)}
value(p *uint) uint: trust arena {load(p)}
raw(p *uint,n uint) uint uses mem:
 t=n as *uint
 q=p+1
 q++
 q-=1
 q[0]+t[1]
"""


def check(qq, seed, cwd, *, seed_checks_only=False):
    if not __debug__:
        raise SystemExit("safety report checks require Python assertions")
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    main, dep = cwd / "main.qq", cwd / "helper.qq"

    def run(*args, exe=qq, code=0):
        r = subprocess.run([exe, *args, main.name], cwd=cwd, env=env, capture_output=True, timeout=15)
        assert r.returncode == code, (args, r.returncode, r.stdout[:500], r.stderr[:500])
        if "--json" in args:
            assert not r.stderr, (args, r.stderr[:500])
            return json.loads(r.stdout)
        return r.stdout, r.stderr

    def report(src, code=0):
        main.write_text(src)
        data = run("safety", "--json", code=code)
        assert data["ok"] == (code == 0), data
        if seed and not seed_checks_only:
            old = run("safety", "--json", exe=seed, code=code)
            # qqc delegates to bin/qq, which may predate all four source counters.
            fields = ("root_extern", *UNRESOLVED)
            assert old == data or old == {k: v for k, v in data.items() if k not in fields}, (old, data)
        if data.get("unchecked_operations") is None:
            assert code == 1 and data["errors"]
            if "unchecked_operations" in data:
                assert data["reachable_trust_count"] is None and data["reachable_extern_count"] is None, data
                assert all(data[k] is None for k in ("unresolved_obligations", *UNRESOLVED)), data
            return data
        audit = run("audit", "--summary", "--json")
        verify = run("verify", "--brief", "--json", code=code)
        for key in ("trust_arena", "uses_mem", "extern", "axioms"):
            assert data[key] == audit[key], (key, data, audit)
        assert data["unsafe_blocks"] == audit["trust"] + audit["trust_arena"]
        for key in ("proved", "disproved", "assumed"):
            assert data[key] == verify[key], (key, data, verify)
        assert data["unresolved_obligations"] == verify["unknown"]
        assert sum(data[k] for k in UNRESOLVED) == data["unresolved_obligations"], data
        parts = ("mem_calls", "raw_pointer_ops", "mem_casts")
        assert data["unchecked_operations"] == sum(data[k] for k in parts)
        assert data["possible_leaks"] == len(data.get("warnings", []))
        tsites = data["reachable_trust_sites"]
        rexts = data["reachable_externs"]
        assert data["reachable_trust_count"] == len(tsites), data
        assert data["reachable_extern_count"] == len(rexts), data
        assert tsites == sorted(tsites, key=lambda r: (r["file"], r["line"], r["fn"])), tsites
        assert rexts == sorted(rexts, key=lambda r: (r["file"], r["line"], r["symbol"], r["c_name"])), rexts
        for row in (*tsites, *rexts):
            assert "/Users/" not in row["file"] and "/tmp/" not in row["file"], row
        return data

    from safety_report_sites import check_sites
    check_sites(report, run, dep, MEM)
    # The shared JSON decoder uses checked input reads. Buffer growth and UTF-8 validation have separate helpers.
    d = report('import std/json\nimport std/str\nmain() uint uses alloc:\n'
               ' if !json.validate("[true,null,false]"): return 1\n'
               ' p=json.parser(" \\"borrowed\\"")\n if p.parse_raw_str()!="borrowed": return 1\n'
               ' b=str.buf_new()\n json.unescape_str("day\\\\tshift",&b) !badjson: return 1\n 0\n')
    for site in d["reachable_trust_sites"]:
        if site["fn"].startswith(("json.", "_json_scan.", "json_ext.")):
            raise AssertionError(f"unexpected JSON trust site {site['fn']}")
    # Empty map constructors and their cleanup use the same storage primitives.
    d = report('import std/map\nmain() uses alloc:\n'
               ' _=map.str_new_keyed(1,2)\n _=map.u64_new_fast()\n _=map.u64_new_keyed(1,2)\n'
               ' _=map.new_fast<uint,uint>()\n _=map.new_keyed<uint,uint>(1,2)\n')
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    assert sites == {"_core_unsafe.empty", "_core_unsafe.dispose"}, sites
    # Transitive reachability: std/sync lists ONLY reachable sync primitives, excluding dead channel/pool code.
    d = report('import std/sync\nmain() uses alloc sync:\n use m=sync.mutex()\n use g=m.guard()\n')
    assert d["ok"] and d["root_unsafe_blocks"] == 0 and d["reachable_extern_count"] == 0, d
    s_fns = {r["fn"] for r in d["reachable_trust_sites"]}
    if not {"sync.mutex", "sync.Mutex.acquire", "sync.Mutex.release", "sync.Mutex.close"} <= s_fns:
        raise AssertionError(s_fns)
    assert not ({"sync.chan", "sync.pool_new", "sync.par_for"} & s_fns), s_fns
    # Replacing a zero-sized owner only checks the index and drops the incoming value.
    token = """import std/collections
mut drops uint
struct Token:
Token.close() uses state: drops++
"""
    d = report(token + "put(d *collections.Deque<Token>,i uint) bool uses state: d.set(i,Token{})\n")
    if d["root_uses_mem"] or d["reachable_trust_count"]:
        raise AssertionError(d)
    # Growing the deque can reserve storage. Neither end needs a ring slot for a zero-sized owner.
    d = report(token + """push(d *collections.Deque<Token>,front bool) uses alloc state:
 if front: d.push_front(Token{})
 else: d.push_back(Token{})
""")
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    growth = {"_core_unsafe.empty", "_core_unsafe.storage", "vec.Vec._grow"}
    if d["root_unsafe_blocks"] or d["root_uses_mem"] or sites - growth:
        raise AssertionError(sites)
    # The range adapter receives a raw context. The worker moves owners through typed slots.
    d = report("import std/par\nimport std/str\nimport std/sync\nimport std/vec\n"
               "move(p const *sync.Pool,v vec.Vec<str.Buf>) vec.Vec<str.Buf> uses alloc sync:\n"
               " par.map_owned(p,v,|b|b)\n")
    sites = {r["fn"] for r in d["reachable_trust_sites"] if r["file"] == "std/par.qq"}
    if d["root_unsafe_blocks"] or d["root_uses_mem"] or sites != {"par.map_owned", "par._run_rwork"}:
        raise AssertionError(sites)
    # Reading a shared value does not touch the condition variable.
    d = report("import std/par\nview(s const *par.Shared<uint>,v *par.SharedLock<uint>) uint uses sync:\n"
               " value=v.get()\n g=v.lock()\n value+*g.as_mut()+*s.as_ref()\n")
    locks = {"sync.Mutex.acquire", "sync.Mutex.release"}
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    if d["root_unsafe_blocks"] or d["root_uses_mem"] or sites != locks | {"_core_unsafe.empty"}:
        raise AssertionError(sites)
    # Check the zero-sized owner separately so scalar swaps cannot mask a missing lock.
    scalars = """import std/par
enum Phase: Idle,Ready
step(n uint) uint: n+1
swap(i *par.Locked<uint>,b *par.Locked<bool>,p *par.Locked<Phase>,
 g *par.Locked<fn(uint) uint>,f *par.Locked<f32>,d *par.Locked<f64>) uses sync:
 _=i.swap(1)
 _=b.swap(true)
 _=p.swap(Phase.Ready)
 _=g.swap(step)
 _=f.swap(1.25)
 _=d.swap(0.5)
"""
    zero = """import std/par
struct Token: _align uint[0]
Token.close() {}
swap(z *par.Locked<Token>) uses sync: _=z.swap(Token{})
"""
    for src in (scalars, zero):
        d = report(src)
        sites = sorted(r["fn"] for r in d["reachable_trust_sites"])
        if d["root_unsafe_blocks"] or d["root_uses_mem"] or sites != sorted(locks):
            raise AssertionError(sites)
    # Writers wake existing waiters without allocating a condition variable.
    d = report("import std/par\nset(v *par.SharedLock<uint>) uses sync: v.set(7)\n")
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    assert sites == locks | {"sync.Cond.wake_all_if_live", "sync._aload"}, sites
    d = report("import std/par\njoin(j *par.Future<uint>) uint uses sync alloc: j.join()\n"
               "close(j *par.Future<uint>) uses sync alloc: j.close()\n")
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    assert d["root_unsafe_blocks"] == d["root_uses_mem"] == 0, d
    assert sites == {"sync.Thread.join", "_core_unsafe.empty", "_core_unsafe.dispose"}, sites
    # Public Shared/OneShot callers keep `mem` private while initialized values use the live helper.
    d = report('import std/par\nmain() uses alloc sync panic:\n'
               ' s=par.shared(1); _=s.take_last()\n t=par.shared(2); t.close()\n'
               ' u=par.shared_lock(3); _=u.take_last()\n v=par.shared_lock(4); v.close()\n'
               ' o=par.oneshot<uint>(); o.send(5); _=o.recv(); o.close()\n q=par.oneshot<uint>(); _=q.try_recv(); q.close()\n')
    sites = {r["fn"]: r["trust_blocks"] for r in d["reachable_trust_sites"]}
    assert d["root_unsafe_blocks"] == d["root_uses_mem"] == 0, d
    shared = {f: n for f, n in sites.items() if f.startswith(("par.Shared.", "par.SharedLock."))}
    if shared != {"par.Shared.take_last": 2, "par.SharedLock._take": 1, "par.SharedLock._release": 1}:
        raise AssertionError(shared)
    assert "mem.Uninit.take" not in sites, sites
    # Both canvas alpha APIs share one host call without exposing memory effects to the caller.
    d = report("import std/web\ninit(e web.El,premul bool) bool uses io:\n"
               " if premul: web.gl_init_premultiplied(e) else: web.gl_init(e)\n")
    blocks = [r["trust_blocks"] for r in d["reachable_trust_sites"]]
    hosts = [r["c_name"] for r in d["reachable_externs"]]
    if blocks != [1] or hosts != ["web_gl_init"] or d["root_unsafe_blocks"] or d["root_uses_mem"]:
        raise AssertionError((blocks, hosts, d["root_unsafe_blocks"], d["root_uses_mem"]))
    # Transitive reachability: two externs where only one is reachable from main lists ONLY the reachable extern.
    d = report('extern "c_used_sym" used_ext(x uint) uint\nextern "c_dead_sym" dead_ext(x uint) uint\n'
               'helper(x uint) uint uses mem: used_ext(x)\ndead_helper(x uint) uint uses mem: dead_ext(x)\n'
               'main() uint: trust { helper(1) }\n')
    assert d["ok"] and d["extern"] == 2 and d["reachable_extern_count"] == 1, d
    assert d["reachable_externs"] == [{"symbol": "main.used_ext", "c_name": "c_used_sym", "file": "main.qq", "line": 1}], d
    assert d["reachable_trust_sites"] == [
        {"fn": "main.helper", "file": "main.qq", "line": 3, "trust_blocks": 0, "trust_arena": 0, "uses_mem": True, "is_std": False},
        {"fn": "main.main", "file": "main.qq", "line": 5, "trust_blocks": 1, "trust_arena": 0, "uses_mem": False, "is_std": False},
    ], d["reachable_trust_sites"]
    out, err = run("safety")
    assert not err and b"reachable_trust=2 reachable_extern=1" in out, (out, err)
    # Absolute path invocation must not leak /tmp/ or /Users/ into reachable manifests.
    abs_r = subprocess.run([qq, "safety", "--json", str(main.resolve())], cwd=cwd, env=env, capture_output=True, timeout=15)
    assert abs_r.returncode == 0 and not abs_r.stderr, abs_r
    abs_d = json.loads(abs_r.stdout)
    assert abs_d["reachable_externs"] == d["reachable_externs"] and abs_d["reachable_trust_sites"] == d["reachable_trust_sites"], abs_d
    assert report("bad(): assert(false)\n", 1)["disproved"] == 1
    assert report("div(n uint) uint: 1/n\n")["unresolved_obligations"] == 1
    # The slice must fit before its known width can prove a later index.
    def check_width(source, proved, unresolved=1):
        data = report(source)
        if (data["proved"], data["unresolved_obligations"]) != (proved, unresolved):
            raise ValueError(f"Unexpected slice or index obligation for {source!r} {data}")

    window = "at(s const []byte,i,j uint) byte:\n w=s[i..i+8]\n w[7]\n"
    check_width(window, 1)
    check_width(window.replace("i+8", "j+8"), 0, 2)
    check_width(window.replace(" w[7]", " w=s[i..j]\n w[7]"), 0, 3)
    row = "sum(s const []byte,i,n uint) uint:\n w=s[i..i+n]\n a=0\n for x..n: a+=w[x] as uint\n a\n"
    check_width(row, 1)
    check_width(row.replace("i+n", "n+i"), 1)
    check_width(row.replace(" a=0", " n++\n a=0"), 0, 2)
    pairs = row.replace("x..n", "x..(1+n)/2")
    check_width(pairs, 2)
    check_width(pairs.replace("x..", "x..="), 1, 2)
    stride = row.replace(" a=0", " m=(n+1)/2\n a=0").replace("x..n: a+=w[x]", "x..m:\n  j=2*x\n  a+=w[j]")
    check_width(stride, 2)
    check_width(stride.replace("2*x", "3*x"), 1, 2)
    check_width(stride.replace("x..", "x..="), 1, 2)
    triples = stride.replace("(n+1)/2", "n/3").replace("2*x", "x*3").replace("w[j]", "w[j+2]")
    check_width(triples, 2)
    check_width(triples.replace("n/3", "(n+1)/3"), 1, 2)
    # A nonempty rounded-up pair count implies a nonempty view, even with uint wrap.
    tail = "struct Size: n uint\ntail(s str,i uint,p Size) byte:\n w=s[i..i+p.n]\n m=(p.n+1)/2\n if m==0: return 0\n k=2*m-1\n k min=p.n-1\n w[k]\n"
    check_width(tail, 2)
    check_width(tail.replace("p.n+1", "p.n+2"), 1, 2)
    check_width(tail.replace(" m=", " p.n++\n m=", 1), 1, 2)
    assert report("head(s str) byte:\n if (s.len+1)/2==0: return 0\n s[0]\n")["proved"] == 2
    assert report(OWNER)["possible_leaks"] == 0
    assert not run("c", "--warn-leaks", "--json").get("warnings")
    discarded = OWNER.replace("x=Handle", "_=Handle")
    assert report(discarded)["possible_leaks"] == 0
    projected = discarded.rstrip() + ".text\n"
    d = report(projected)
    assert d["possible_leaks"] == 1
    warn, = d["warnings"]
    assert (warn["code"], warn["file"], warn["line"], warn["col"]) == ("E131", "main.qq", 4, 4)
    assert run("c", "--warn-leaks", "--json")["warnings"] == [warn]
    for command in (("c", "--warn-leaks"), ("check", "--warn-leaks"), ("safety",)):
        out, err = run(*command)
        assert err.count(b"warning[E131]") == 1
        if command == ("safety",):
            assert b"possible_leaks=1" in out
    assert report(OWNER + " x.close()\n")["possible_leaks"] == 0
    d = report(OWNER + " x.close()\n x.close()\n", 1)
    assert d["ownership_errors"] == 1 and d["errors"][0]["code"] == "E123", d
    assert d["unchecked_operations"] is None and d["unresolved_obligations"] is None
    check_diagnostic_sites(qq, seed, cwd, main, run, report)
    report("f(\n", 1)
    main.unlink()
    assert run("safety", "--json", code=1)["errors"][0]["code"] == "E001"

    for args in (["--json"], ["--bad", "--json"]):
        p = subprocess.run([qq, "safety", *args], cwd=cwd, env=env, capture_output=True, timeout=10)
        assert p.returncode == 2 and not p.stderr, p
        assert json.loads(p.stdout)["errors"][0]["code"] == "E001"

    main.write_text("answer(n uint=1) uint: n\nmain(): assert(helper.value()==answer())\n")
    dep.write_text("value() uint: 1\n")
    with session(qq, cwd, main.name) as query:
        clean = same(query, "c", "safety", "x main", "s", "safety")
        assert clean["ok"] and clean["possible_leaks"] == 0
        dep.write_text("value() uint: 1\n" + OWNER)
        assert same(query, "safety", "c", "safety")["possible_leaks"] == 0
        dep.write_text("value() uint: 1\n" + discarded)
        assert same(query, "safety", "c", "safety")["possible_leaks"] == 0
        dep.write_text("value() uint: 1\n" + projected)
        assert same(query, "safety", "c", "safety")["possible_leaks"] == 1
        dep.write_text("value() uint: 1\n" + OWNER + " x.close()\n x.close()\n")
        assert same(query, "safety", "c", "safety")["ownership_errors"] == 1
        dep.write_text('value() uint: 1\nf() uses alloc:\n use b=str.buf_new()\n s=b.as_str()\n b.push("abc")\n _=s.len\n')
        err, = same(query, "safety", "c")["errors"]
        assert err["mutation"] == {"file": "helper.qq", "line": 5, "col": 2}, err
        assert err["binding"] == {"file": "helper.qq", "line": 4, "col": 2}, err
        dep.write_text("value(\n")
        assert not same(query, "safety", "c")["ok"]
        dep.write_text("value() uint: 1\n")
        assert same(query, "x main", "safety") == clean
        main.write_text(MEM)
        assert same(query, "safety", "s", "c", "safety")["unchecked_operations"] == 9
        assert not query("safety unknown")["ok"]
        # F08: dep TCB excluded from root_unsafe_blocks / root_uses_mem in standalone & qq serve.
        dep.write_text("raw(p *uint) uint uses mem: load(p)\nvalue(p *uint) uint: trust {raw(p)}\narena_v(p *uint) uint: trust arena {load(p)}\n")
        main.write_text("main(p *uint) uint: helper.value(p)+helper.arena_v(p)\n")
        d = same(query, "safety")
        assert (d["unsafe_blocks"], d["uses_mem"], d["root_unsafe_blocks"], d["root_uses_mem"]) == (2, 1, 0, 0), d
        main.write_text("mine(p *uint) uint uses mem: load(p)\nmain(p *uint) uint: helper.value(p)+helper.arena_v(p)+trust {mine(p)}\n")
        d = same(query, "safety")
        assert (d["unsafe_blocks"], d["uses_mem"], d["root_unsafe_blocks"], d["root_uses_mem"]) == (3, 2, 1, 1), d
        # Live edit toggling reachable externs in qq serve matches cold qq safety --json byte-for-byte.
        dep.write_text('extern "c_live" ext_a() uint\nextern "c_dead" ext_b() uint\nrun_a() uint: trust { ext_a() }\nrun_b() uint: trust { ext_b() }\n')
        main.write_text("main() uint: helper.run_a()\n")
        d = same(query, "safety")
        assert d["reachable_externs"] == [{"symbol": "helper.ext_a", "c_name": "c_live", "file": "helper.qq", "line": 1}], d
        main.write_text("main() uint: helper.run_b()\n")
        d = same(query, "safety")
        assert d["reachable_externs"] == [{"symbol": "helper.ext_b", "c_name": "c_dead", "file": "helper.qq", "line": 2}], d
        dep.write_text("raw(p *uint) uint uses mem: load(p)\nvalue(p *uint) uint: trust {raw(p)}\narena_v(p *uint) uint: trust arena {load(p)}\n")
        main.write_text("mine(p *uint) uint uses mem: load(p)\nmain(p *uint) uint: helper.value(p)+helper.arena_v(p)+trust {mine(p)}\n")
    with session(qq, cwd, main.name, dep.name) as query:
        d = same(query, "safety")
    assert (d["unsafe_blocks"], d["uses_mem"], d["root_unsafe_blocks"], d["root_uses_mem"], d["root_extern"]) == (3, 2, 3, 2, 0), d
    (cwd / "qq.toml").write_text('entry = "main.qq"\n')
    with session(qq, cwd) as query:
        d = same(query, "safety")
        assert (d["unsafe_blocks"], d["uses_mem"], d["root_unsafe_blocks"], d["root_uses_mem"]) == (3, 2, 1, 1), d
    (cwd / "qq.toml").unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path)
    parser.add_argument("--seed-checks-only", action="store_true",
                        help="run Stage 0 check diagnostics without forwarding safety to Selfhost")
    args = parser.parse_args()
    if args.seed_checks_only and not args.qqc:
        parser.error("--seed-checks-only requires --qqc")
    with tempfile.TemporaryDirectory() as tmp:
        check(args.qq.resolve(), args.qqc and args.qqc.resolve(), Path(tmp), seed_checks_only=args.seed_checks_only)
    print("safety report checks passed")
