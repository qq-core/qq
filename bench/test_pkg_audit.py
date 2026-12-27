#!/usr/bin/env python3
"""Check package effect discovery in tests, defaults, imports and builtins."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from test_pkg_unsafe_policy import Project

ROOT = Path(__file__).resolve().parent.parent


def _run(qq: Path, source: str, allow: str = "pure", extra: tuple[str, ...] = ()):
    with tempfile.TemporaryDirectory(prefix="qq-pkg-audit-") as td:
        root = Path(td)
        app = root / "app"
        pkg = root / "fixture"
        app.mkdir()
        pkg.mkdir()
        (app / "qq.toml").write_text('name="app"\n[deps]\nfixture={path="../fixture"}\n')
        (pkg / "qq.toml").write_text('name="fixture"\nversion="1.0.0"\n')
        (pkg / "lib.qq").write_text(source)
        env = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                   QQ_STD=str((ROOT / "std").resolve()))
        args = [qq, "add", "fixture=path:../fixture", "--allow-effects", allow, *extra, "--json"]
        result = subprocess.run(args, cwd=app, env=env, text=True, capture_output=True, timeout=30)
        assert not result.stderr, (args, result.stderr)
        return result.returncode, json.loads(result.stdout)


def _denied(old: Path | None, new: Path, source: str, effect: str = "io", old_missed: bool = True):
    if old is not None and old_missed:
        old_rc, old_data = _run(old, source)
        assert old_rc == 0 and old_data["pkgs"][0]["uses"] == "pure", (old_rc, old_data)
    new_rc, new_data = _run(new, source)
    assert new_rc == 1 and new_data["err"] == "fixture effect_denied:" + effect, (new_rc, new_data)


def _pure(old: Path | None, new: Path, source: str):
    bins = (old, new) if old is not None else (new,)
    for qq in bins:
        rc, data = _run(qq, source)
        assert rc == 0 and data["pkgs"][0]["uses"] == "pure", (qq, rc, data)


def _allowed(new: Path, source: str, allow: str, expected: str | None = None):
    rc, data = _run(new, source, allow)
    want = expected if expected is not None else allow.replace(",", " ")
    assert rc == 0 and data["pkgs"][0]["uses"] == want, (rc, data)


def _command_surface(new: Path):
    with tempfile.TemporaryDirectory(prefix="qq-pkg-audit-commands-") as td:
        root = Path(td)
        app = root / "app"
        pkg = root / "fixture"
        app.mkdir()
        pkg.mkdir()
        (app / "qq.toml").write_text('name="app"\n[deps]\nfixture={path="../fixture"}\n')
        (pkg / "qq.toml").write_text('name="fixture"\nversion="1.0.0"\n')
        (pkg / "lib.qq").write_text('_private() int: sys_hash_seed()\n')
        env = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                   QQ_STD=str((ROOT / "std").resolve()))
        def call(*args: str):
            result = subprocess.run([new, *args, "--json"], cwd=app, env=env,
                                    text=True, capture_output=True, timeout=30)
            assert not result.stderr, (args, result.stderr)
            return result.returncode, json.loads(result.stdout)
        rc, data = call("add", "fixture=path:../fixture", "--allow-effects", "io")
        assert rc == 0 and data["pkgs"][0]["uses"] == "io", data
        rc, data = call("info", "fixture")
        assert rc == 0 and data["uses"] == "io", data
        for args in (("sync", "--locked", "--allow-effects", "io"), ("pkg-verify",)):
            rc, data = call(*args)
            assert rc == 0 and data.get("ok") is True, (args, rc, data)


def _expect(package, capability, *sites):
    return {"package": package, "capability": capability, "required_by": [
        {"function": f"{package}.{function}", "file": "src/lib.qq", "line": line}
        for line, function in sites
    ]}


def _report(p, expected, grant=None):
    def snapshot():
        return {path.relative_to(p.base): (path.stat().st_mtime_ns, path.read_bytes())
                for path in p.base.rglob("*") if path.is_file()}

    before = snapshot()
    for _ in range(2):
        rows = p.run("pkg-audit")
        assert rows == expected, (rows, expected)
    result = subprocess.run([p.qq, "pkg-audit"], cwd=p.app, env=p.config, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0 and not result.stderr, result
    if grant is not None:
        for group in expected:
            heading = f"{group['package']} {group['capability']} ({grant})"
            assert heading in result.stdout, result
            for row in group["required_by"]:
                assert f"{row['file']}:{row['line']}  {row['function']}" in result.stdout, result
    assert before == snapshot(), "pkg-audit changed the project, registry or caches"


def _typed_pointers(p):
    p.doc.write_text('name="client"\n')
    entry = p.src / "main.qq"
    entry.write_text("main() { x=7; _=x }\n")
    _report(p, [])
    p.package("calc", """rw(p *uint,n uint) uint { *p=n; *p }
read<T>(p const *T) T: *p
value(p *uint) uint: *(p as const *uint)
""")
    entry.write_text("""import calc as c
main() uint:
 x=1
 _=c.rw(&x,2)
 c.value(&x)+c.read<uint>(&x)
""")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n')
    p.run("sync", "--allow-effects=pure")
    p.run("check")
    _report(p, [])


def _reachable(p):
    p.package("leaf", """mut G uint = trust { 7 }
extern "pulse" pulse() uses mmio
extern "sample" sample() uses mem
touch(p *uint) uint uses mem state: p[0]+G
optional(p *uint=0 as *uint) uint uses mem: 0
""")
    p.package("calc", """import leaf
import std/bytes
extern "host" sample(x uint) uint uses io
extern "idle" idle() uses io
_unused(p *uint) uint: p[0]
struct Owner: x uint
Owner.close(): trust { _=x }
invoke(f fn(*uint) uint,p *uint) uint: f(p)
read(p *uint) uint: trust { load(p) }
run(p *uint,b const *byte) uint uses mem io mmio state:
 v=Owner{4}
 defer { _=sample(3) }
 _=invoke(read,p)
 _=p[0]+p[1]
 f=bytes.r_u16_le
 _=f(b,0)
 _=leaf.touch(p)
 _=leaf.optional(p)
 leaf.pulse()
 leaf.sample()
 _=v.x
 return 7
 _=idle()
""", '[deps]\nleaf="1.0.0"\n')
    (p.src / "main.qq").write_text("""import calc as c
main() uint uses mem io mmio state:
 x=1
 b byte=7
 c.run(&x,&b)
""")
    base = 'name="client"\n[deps]\ncalc="1.0.0"\n'
    p.doc.write_text(base + '[allow-unsafe]\ncalc=["all"]\nleaf=["all"]\n')
    p.run("sync")
    p.run("check")
    expected = [
        _expect("calc", "extern", (3, "sample")),
        _expect("calc", "mem", (9, "read"), (12, "run"), (14, "run"), (15, "run"),
                (17, "run"), (18, "run"), (19, "run"), (20, "run")),
        _expect("calc", "mmio", (19, "run")),
        _expect("calc", "trust", (7, "Owner.close"), (9, "read")),
        _expect("leaf", "extern", (2, "pulse"), (3, "sample")),
        _expect("leaf", "mem", (3, "sample"), (4, "touch")),
        _expect("leaf", "mmio", (2, "pulse")),
        _expect("leaf", "trust", (1, "G")),
    ]
    _report(p, expected, "granted")
    p.doc.write_text(base)
    p.run("check", fail=("[allow-unsafe]",))
    _report(p, expected, "missing grant")
    p.run("check", fail=("[allow-unsafe]",))


def _edges(p):
    # A package that forwards effects also needs grants at its own call sites.
    p.package("leaf", """pulse() uses mmio: asm_u32(0xd503201f)
load_at(p *uint) uint uses mem: p[0]
""")
    p.package("calc", """import leaf
run(p *uint) uint uses mmio mem:
 leaf.pulse()
 leaf.load_at(p)
""", '[deps]\nleaf="1.0.0"\n')
    (p.src / "main.qq").write_text("import calc\nmain() uint uses mmio mem:\n x=3\n calc.run(&x)\n")
    doc = 'name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\nleaf=["all"]\n'
    p.doc.write_text(doc + 'calc=["all"]\n')
    p.run("sync")
    expected = [
        _expect("calc", "mem", (4, "run")),
        _expect("calc", "mmio", (3, "run")),
        _expect("leaf", "mem", (2, "load_at")),
        _expect("leaf", "mmio", (1, "pulse")),
    ]
    for allow, missing in (("mem", "mmio"), ("mmio", "mem")):
        p.doc.write_text(doc + f'calc=["{allow}"]\n')
        p.run("check", fail=("[allow-unsafe]", "calc", f"'{missing}'"))
        _report(p, expected)


def _alias_paths(p):
    # One source can be mounted twice with independent grants.
    dep = p.package("calc", "import sub/parts\nvalue(p *uint) uint uses mem: parts.read(p)\n")
    sub = dep / "src/sub"
    sub.mkdir()
    (sub / "parts.qq").write_text("read(p *uint) uint uses mem: p[0]\n_idle(p *uint) uint uses mem: load(p)\n")
    (p.src / "main.qq").write_text("import calc as a\nimport clone as b\nmain() uint uses mem:\n x=1\n a.value(&x)+b.value(&x)\n")
    base = ('name="client"\n[deps]\ncalc={path="../registry/dist/calc"}\nclone={path="../registry/./dist/calc/."}\n'
            '[allow-unsafe]\ncalc=["mem"]\n')
    p.doc.write_text(base + 'clone=["mem"]\n')
    p.run("sync")
    p.doc.write_text(base)
    p.run("check", fail=("[allow-unsafe]", "clone", "mem"))
    sites = [{"function": "parts.read", "file": "src/sub/parts.qq", "line": 1}]
    _report(p, [{"package": alias, "capability": "mem", "required_by": sites} for alias in ("calc", "clone")])


def _defaults(p):
    p.package("leaf", "read(p *uint=0 as *uint) uint uses mem: 0\n")
    entry = p.src / "main.qq"
    p.doc.write_text('name="client"\n[deps]\nleaf="1.0.0"\n[allow-unsafe]\nleaf=["mem"]\n')
    p.run("sync")
    for name, args in (("main", ""), ("entry", "p *uint")):
        prefix = f"import leaf\n{name}({args}) uint uses mem:\n"
        entry.write_text(prefix + (" x=2\n leaf.read(&x)\n" if not args else " leaf.read(p)\n"))
        _report(p, [])
        entry.write_text(prefix + " leaf.read()\n")
        _report(p, [_expect("leaf", "mem", (1, "read"))], "granted")


def _branches(p):
    # The parameter shadows the constant. Both outcomes are possible, but the
    # right operand of a short circuit and code after a sure return can be dead.
    p.package("calc", """const OFF=false
_dead() bool: trust { true }
_probe() bool: trust { false }
_then() bool: trust { true }
_else() bool: trust { false }
live(OFF bool) bool:
 if OFF: return _then()
 elif _probe()&&false: return _dead()
 elif OFF||true: return _else()
 _dead()
read(p const *uint) uint:
 if OFF: _=_dead()
 while false: _=_dead()
 _=false&&_dead()
 _=true||_dead()
 trust { *p }
const LIMIT=3
_once() bool: trust { true }
_hit() bool: trust { false }
_unknown() bool: trust { false }
_return() bool: trust { true }
select(limit uint) bool:
 for i..0 if _dead(): _=_dead()
 for i in LIMIT..LIMIT: _=_dead()
 for i in LIMIT..=LIMIT: _=_once()
 _=match LIMIT { 0..3: _dead(), 3..=5: _hit(), _: _dead() }
 match limit {
  LIMIT: _=_unknown()
  _: _=false
 }
 match !OFF {
  true: return _return()
  _: _=_dead()
 }
 _dead()
""")
    (p.src / "main.qq").write_text("""import calc
main() uint:
 x=7
 _=calc.live(true)
 _=calc.select(x)
 calc.read(&x)
""")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    p.run("sync")
    p.run("check")
    _report(p, [_expect("calc", "trust", (3, "_probe"), (4, "_then"), (5, "_else"), (16, "read"),
                        (18, "_once"), (19, "_hit"), (20, "_unknown"), (21, "_return"))], "granted")


def _joined_paths(p):
    # Dropping a live call loses the transitive leaf site. Keeping a dead call
    # adds a distinct leaf site, even when another caller already needs mem.
    leaves = ("dead", "branch", "partial", "escape", "finite", "header", "resume")
    p.package("leaf", "".join(f"{name}(p *uint) bool uses mem: p[0]!=0\n" for name in leaves))
    p.package("calc", """import leaf
_left() bool: trust { true }
choose(x bool,p *uint) bool uses mem:
 _=(if _left(): false else: false)&&leaf.dead(p)
 _=(match x&&false { true: true, _: false })&&leaf.dead(p)
 _=(if x: false else: true)&&leaf.branch(p)
 match x { true: return true, _: false else return false }
 leaf.dead(p)
partial(x bool,p *uint) bool uses mem:
 match x { true: false else return false }
 leaf.partial(p)
forever(x bool,p *uint) bool uses mem:
 while x||true { if false: break; return true }
 leaf.dead(p)
escape(x bool,p *uint) bool uses mem:
 while x||true { x else break; return true }
 leaf.escape(p)
once(x bool,p *uint) bool uses mem:
 for i in 4..=4 if x||true: return true
 leaf.dead(p)
finite(x bool,p *uint) bool uses mem:
 for i..1 { *(if x: continue else: p)=if true: return true else: 0 }
 leaf.finite(p)
nested(x bool,p *uint) bool uses mem:
 for j..1:
  for i..=0 inv (if x: break else: true): return false
  return leaf.header(p)
 false
exit(x bool,p *uint) bool uses mem:
 _=x&&(if true: return true else: false)
 (if true: return false else: true)&&leaf.dead(p)
enum Side: Left, Right
resume(s Side,o ?bool,p *uint) bool uses mem:
 o ??= if true: return false else: true
 match s { .Left: return true, .Right: return false }
 leaf.resume(p)
eager(x bool,p *uint) bool uses alloc mem:
 if x: _=f"{(if true: return false else: 1)}{leaf.dead(p)}"
 else: _=1 in ((if true: return false else: 1),2)
 leaf.dead(p)
""", '[deps]\nleaf="1.0.0"\n')
    (p.src / "main.qq").write_text("""import calc
entry(x bool,p *uint) uses alloc mem:
 _=calc.eager(x,p)
 _=calc.choose(x,p)
 _=calc.partial(x,p)
 _=calc.forever(x,p)
 _=calc.escape(x,p)
 _=calc.once(x,p)
 _=calc.finite(x,p)
 _=calc.nested(x,p)
 _=calc.exit(x,p)
 _=calc.resume(7 as calc.Side,x,p)
""")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["all"]\nleaf=["mem"]\n')
    p.run("sync")
    p.run("check")
    # An existing optional can skip the return, and a cast can leave all named variants unmatched.
    _report(p, [_expect("calc", "mem", (6, "choose"), (11, "partial"), (17, "escape"),
                        (23, "finite"), (27, "nested"), (36, "resume")),
                _expect("calc", "trust", (2, "_left")),
                _expect("leaf", "mem", (2, "branch"), (3, "partial"), (4, "escape"),
                        (5, "finite"), (6, "header"), (7, "resume"))], "granted")


def _trusted_method(p):
    p.package("calc", """append(a *Buf,p const *byte) uses alloc:
 trust { a.push_hex_bytes(p,1) }
""")
    (p.src / "main.qq").write_text("""import calc
import std/str
main() uses alloc:
 use b=str.buf_new()
 v byte=7
 calc.append(&b,&v)
""")
    base = 'name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\n'
    p.doc.write_text(base + 'calc=["trust","mem"]\n')
    p.run("sync")
    p.run("check")
    p.doc.write_text(base + 'calc=["trust"]\n')
    p.run("check", fail=("[allow-unsafe]", "mem"))
    _report(p, [_expect("calc", "mem", (2, "append")), _expect("calc", "trust", (2, "append"))])


def _resolved(p):
    p.package("calc", """struct Row: tag uint
read<T>(p *T) uint uses mem:
 _=load(p)
 1
call(f OwnedFn(*uint) uint uses mem,p *uint) uint uses mem alloc: f(p)
_hidden(p *uint) uint: trust { load(p) }
layout(p *uint) uint uses mem: sizeof(_hidden(p))+alignof(load(p))+_hidden(p).size
""")
    (p.src / "main.qq").write_text("""import calc
struct Row: tag uint
entry(a *Row,b *calc.Row,p *uint) uint uses mem alloc:
 _=calc.layout(p)
 _=calc.call(move |v *uint| { load(v) },p)
 calc.read<Row>(a)+calc.read<calc.Row>(b)
""")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["mem","trust"]\n')
    p.run("sync")
    _report(p, [_expect("calc", "mem", (3, "read<calc.Row>"), (3, "read<main.Row>"), (5, "call"))])


def _cleanup(p):
    p.package("calc", """struct Item: x uint
Item.close(): trust { _=x }
struct Wrapper: item Item
struct Unused: x uint
Unused.close(): trust { _=x }
value() uint:
 if false:
  u=Unused{9}
  _=u.x
 w=Wrapper{Item{7}}
 w.item.x
""")
    (p.src / "main.qq").write_text("import calc\nmain() uint: calc.value()\n")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\ncalc=["trust"]\n')
    p.run("sync")
    _report(p, [_expect("calc", "trust", (2, "Item.close"))], "granted")


def _invalid(p):
    def reject(message, *args):
        before = p.snapshot()
        row = p.run("pkg-audit", *args, fail=(message,))
        assert row["ok"] is False and message in row["err"], row
        assert before == p.snapshot()

    reject("no_qq_toml")
    reject("unexpected_arg:extra", "extra")
    reject("bad_flag:--locked", "--locked")
    p.doc.write_text('name="client"\n')
    reject("src/main.qq")
    entry = p.src / "main.qq"
    entry.write_text("main() uint: missing()\n")
    reject("missing")
    p.doc.write_text('name="client"\n[deps]\ncalc="1.0.0"\n')
    entry.write_text("import calc\nmain() uint: calc.value()\n")
    reject("calc")


def _audit(new):
    for case in (_typed_pointers, _reachable, _edges, _alias_paths, _defaults, _branches,
                 _joined_paths, _trusted_method, _resolved, _cleanup, _invalid):
        with tempfile.TemporaryDirectory(prefix="qq-pkg-audit-") as folder:
            case(Project(Path(folder), new, new))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--old", type=Path, default=None)
    args = parser.parse_args()
    old = args.old.resolve() if args.old is not None else None
    new = args.qq.resolve()
    _denied(old, new, 'import std/os as host\ntest "command": _=host.exec(["echo"])\n')
    _denied(old, new, 'import std/time\ntest "clock": _=time.now()\n')
    _denied(old, new, 'test "seed": _=sys_hash_seed()\n')
    _denied(old, new, 'test "clock": _=sys_clock_ms(true)\n')
    _denied(old, new, 'import std/time: since_boot\ntest "boot": _=since_boot()?\n')
    _denied(old, new, 'import std/time\ntest "clock": _=time.unix_ms_i64()?\n')
    _denied(old, new, 'import std/time\nprobe(ms uint = time.unix_ms()) uint: ms\n')
    _denied(old, new, 'import std/time: now\ntest "clock": _=now()\n')
    _denied(old, new, 'import std/time.*\ntest "clock": _=now()\n')
    _denied(old, new, 'import std/str.*\nimport std/time.*\ntest "clock": _=now()\n')
    _denied(old, new, 'import std/rand\ntest "random":\n b byte[1]\n rand.fill_random(b[..])?\n')
    _denied(old, new, 'import std/glob\ntest "walk": _=glob.walk(".","*")?\n')
    _denied(old, new, 'import std/map\ntest "map": _=map.str_new()\n')
    _denied(old, new, 'import std/owned_map\ntest "owned": _=owned_map.new<uint>()\n')
    _denied(old, new, 'import std/collections\ntest "set": _=collections.str_set()\n')
    _denied(old, new, 'import std/http\ntest "http": _=http.get("127.0.0.1",80,"/",64)?\n', "io net")
    _denied(old, new, 'import std/os as host\ntest "fnval":\n f=host.exec\n _=f(["echo"])\n')
    _denied(old, new, 'import std/time: now\ntest "fnval":\n f=now\n _=f()\n')
    _denied(old, new, 'import std/str.*\nimport std/os.*\ntest "multi_wild": _=exec(["echo"])\n', old_missed=False)
    _denied(old, new, 'import std/os as host\nf() { g=host.exec; _=g(["echo"]) }\n', old_missed=False)
    _denied(old, new, 'import std/os: exec\nf() { g=exec; _=g(["echo"]) }\n', old_missed=False)
    _pure(old, new, 'import std/time\ntest "pure": _=time.from_ms(3)\n')
    _pure(old, new, 'import std/rand\ntest "pure": _=rand.rng(7)\n')
    _pure(old, new, 'import std/glob\ntest "pure": _=glob.is_match("a","a")\n')
    _pure(old, new, 'import std/map\ntest "pure": _=map.str_new_fast()\n')
    _pure(old, new, 'import std/owned_map\ntest "pure": _=owned_map.new_keyed<uint>(1,2)\n')
    _pure(old, new, 'import std/http\nimport std/str\ntest "pure":\n b=str.buf_new()\n _=http.parse_req_buf(b,64)?\n')
    _allowed(new, 'import std/time\ntest "clock": _=time.sleep_ms(0)\n', "sync")
    _allowed(new, 'import std/os as host\ntest "command": _=host.exec(["echo"])\n', "io")
    _allowed(new, 'import std/http\ntest "http": _=http.get("127.0.0.1",80,"/",64)?\n', "io,net")
    _command_surface(new)
    _audit(new)
    print("PASS package effects, grants and reachable capability provenance")


if __name__ == "__main__":
    main()
