#!/usr/bin/env python3
"""Verify complete host-effect discovery across stdlib modules, constructors, types and methods."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

import pkg_audit_callable
from test_pkg_audit import _require

ROOT = Path(__file__).resolve().parent.parent


def _run(
    qq: Path, source: str, allow: str = "pure", check_first: bool = False,
    effect: str = "", helper: str = "", facade: str = "",
):
    with tempfile.TemporaryDirectory(prefix="qq-pkg-audit-complete-") as td:
        root = Path(td).resolve()
        app = root / "app"
        pkg = root / "fixture"
        app.mkdir()
        pkg.mkdir()
        # The explicit grant must pass before --allow-effects can test the summary.
        doc = 'name="app"\n[deps]\nfixture={path="../fixture"}\n'
        caps = [cap for cap in effect.split() if cap in ("mem", "trust")]
        if caps:
            doc += f"[allow-unsafe]\nfixture={json.dumps(caps)}\n"
        (app / "qq.toml").write_text(doc)
        (pkg / "qq.toml").write_text('name="fixture"\nversion="1.0.0"\n')
        lib = pkg / "lib.qq"
        lib.write_text(source)
        for name, text in (("helper.qq", helper), ("facade.qq", facade)):
            if text:
                (pkg / name).write_text(text)
        env = dict(
            os.environ,
            TMPDIR=str(root),
            QQ_HOME=str(root / "home"),
            QQ_CACHE=str(root / "cache"),
            QQ_STD=str((ROOT / "std").resolve()),
        )
        if check_first:
            chk = subprocess.run([qq, "check", str(lib)], env=env, text=True, capture_output=True, timeout=30)
            _require(chk.returncode == 0, (source, chk.stdout, chk.stderr))
        args = [qq, "add", "fixture=path:../fixture", "--allow-effects", allow, "--json"]
        result = subprocess.run(args, cwd=app, env=env, text=True, capture_output=True, timeout=30)
        _require(not result.stderr, (args, result.stderr))
        return result.returncode, json.loads(result.stdout)


def _denied(
    old: Path | None,
    new: Path,
    source: str,
    effect: str,
    old_missed: bool = True,
    compile_check: bool = True,
):
    if old is not None and old_missed:
        old_rc, old_data = _run(old, source)
        _require(old_rc == 0 and old_data["pkgs"][0]["uses"] == "pure", (source, old_rc, old_data))
    new_rc, new_data = _run(new, source, check_first=compile_check, effect=effect)
    _require(new_rc == 1 and new_data["err"] == "fixture effect_denied:" + effect, (source, new_rc, new_data))


def _pure(old: Path | None, new: Path, source: str, compile_check: bool = True):
    bins = (old, new) if old is not None else (new,)
    for idx, qq in enumerate(bins):
        rc, data = _run(qq, source, check_first=(compile_check and idx == len(bins) - 1))
        _require(rc == 0 and data["pkgs"][0]["uses"] == "pure", (qq, source, rc, data))


def _pointer_effects(old: Path | None, new: Path):
    import pkg_audit_pointers

    pkg_audit_pointers.check(old, new, _denied, _pure, _run, _require)


def _index_effects(old: Path | None, new: Path):
    # Keep each raw pointer operation in its own package.
    for source in (
        "struct Row: data *byte\n_read(r Row) byte: r.data[0]",
        "struct Row<T>: data T\n_read(r Row<*byte>): _=r.data[..1]",
        "_read(b byte):\n p=&b\n _=p[0]",
        "_read(s []*byte): _=s[..1][0][..1]",
        "struct Row<T>: data []T\n_read(r Row<*byte>): _=r.data[0][0]",
        "struct Row: data *byte\nRow.item() *byte: data\n_read(r Row): _=r.item()[0]",
        "struct Buf: value uint\n_read(b Buf): _=(&b)[0]",
        "_read(get Fn() *byte): _=get()[0]",
        "struct Row<T>: p *T\n_read(ok bool,r Row<byte>,p *u8): _=(if ok: r.p else: p)[..1]",
        "struct Row<T>: p ?T\n_read(r Row<*byte>):\n if p=r.p: _=p[0]",
        "import std/vec as v\nstruct Row<T>: data *T\n_read(r Row<v.Vec<*byte>>): _=r.data[0][0]",
    ):
        _denied(old, new, source + "\n", "mem")

    _denied(None, new, "struct Row<T>: p *byte\n_step(ok bool,r Row<byte>,p *byte): _=(if ok: r.p else: p)+1\n", "mem")
    _pure(None, new, """import std/vec as v
import std/time.*
struct Row<T>: data *T
read(r Row<v.Vec<byte>>,s Row<Buf>,items []*byte) byte:
 q=r.data
 _=q[..1]
 _=s.data[0]
 _=items[0]
 q[0]
_bounded(b Buf) byte: (&b)[0]
_choose(ok bool,a,b Row<Buf>): _=(if ok: a.data else: b.data)[0]
""")


def _view_effects(old: Path | None, new: Path):
    for source in (
        "_read(s const []byte): _=s as []byte",
        "take(p *byte) *byte: p\n_read(p *byte):\n f=take\n _=f(p)[0]",
        "_read(n u32):\n a=[n]\n _=a[..] as bytes",
        "_read(n uint):\n a=[n,n]\n _=a as []byte",
        "_read(s str): _=s as bytes",
        "_read(s []u32): _=s[..1] as []byte",
        "_read(s str): _=s.len as *byte",
        "_read(): _=sizeof(int) as *byte",
        "_read():\n x=1\n _=(&x) as *byte",
        "_read(a []byte):\n n=a.len\n _=(&n)[0]",
        "_read(a const []byte): _=bytes(a)",
        "_read(a str): _=str(a).ptr",
        "_read(a const *Vec<byte>): _=a[..] as []byte",
        "_read(p *byte):\n f=|| p\n _=f()[0]",
        "load(p *byte) *byte!err: p\n_read(p *byte):\n q=load(p) !_ : p\n _=q[0]",
        "struct R<T>: p T\nR<U>.get() U: p\n_read(r R<*byte>): _=r.get()[0]",
        "_read(p const *int): _=(&*p) as *int",
        "_read(s const []byte):\n p=&s[0]\n _=p as *byte",
        "_read(ok bool,p *byte):\n q=if ok: return else: p\n _=q[0]",
        "_read(ok bool,x byte,y *byte): _=(if ok: &x else: y)[0]",
        "_read(ok bool,x const *byte,y *byte): _=(if ok: y else: x)[..1]",
        "_read(ok bool,x,y []*byte): _=(if ok: x[..1] else: y[..1])[0][0]",
        '_read(x int): _=f"{x}".ptr',
        "_read(p ?*byte):\n while x=p:\n  _=x[0]\n  break",
        "_read(a []*byte):\n for i,p in a: _=p[i]",
        "pair(p *byte) (*byte,uint): (p,0)\n_read(p *byte):\n x,i=pair(p)\n _=x[i]",
        "id<T>(p T) T: p\n_read(p *byte):\n f=id<*byte>\n _=f(p)[0]",
        "struct R: p *byte\nR.data() *byte: p\nR._read(): _=data()[0]",
        "struct R<T>: p T\nstruct S<T>: r R<T>\n_read(s S<*byte>): _=s.r.p[0]",
    ):
        _denied(old, new, source + "\n", "mem")

    # A global already counts as state. Its initializer also determines the element type.
    source = "_read():\n if q=slot: _=q[0]\nmut slot=read()\nread() ?*byte: none\n"
    if old is not None:
        rc, data = _run(old, source, allow="state")
        _require(rc == 0 and data["pkgs"][0]["uses"] == "state", (rc, data))
    _denied(None, new, source, "mem state")
    _pure(None, new, """struct R<T>: p *T
struct S<T>: r R<T>
R<T>.data() *T: p
id<T>(p *T) *T: p
_copy(x str,v *Vec<byte>):
 _=(&x[0]) as const *byte
 _=v as const *Vec<u8>
_read(s S<Buf>,r R<byte>,a const []byte,b []byte,items []*Buf):
 n=b.len
 i=n+1
 _=(&i) as *uint
 xs=[byte(1),byte(2)]
 _=xs as []byte
 _=(&n) as *uint
 _=id(s.r.p)[0]
 _=r.data() as const *u8
 _=a as str
 _=b as const []byte
 _=(&a[0]) as const *byte
 _=(&b[0]) as *byte
 for x in items: _=x[0]
""")
    # A wildcard can provide a user record with a prelude name.
    source = "import helper.*\n_read(b *Buf): _=b[0]\n"
    for helper, want in (("value() int: 0", "pure"), ("struct Buf: n uint", "mem")):
        rc, data = _run(new, source, "mem", True, "mem", helper + "\n")
        _require(rc == 0 and data["pkgs"][0]["uses"] == want, (helper, rc, data))


def _value_casts(old: Path | None, new: Path):
    pair = "struct Pair<A,B>: x A,y B\nPair<B,A>.pick(): y\n_read(p Pair<uint,str>): _=p.pick() as "
    _pure(None, new, pair + "str\n")
    _denied(old, new, pair + "uint\n", "mem")
    # The callee's uint is concrete even when the caller declares a parameter with that name.
    _denied(None, new, "get() uint: 1\n_cast<uint>(): _=get() as ?uint\n_r(): _cast<str>()\n", "mem")
    box = "struct B<T>: x ?T\nB<uint>.get() ?uint: x\nB<U>._read():\n if y=get(): _=y as "
    _pure(None, new, box + "U\n_r(b B<str>): b._read()\n")
    _denied(None, new, box + "word\n_r(b B<str>): b._read()\n", "mem")
    _pure(None, new, "import std/ws_session as w\n_r(s const *w.Session): _=uint(s.closing())\n")
    _pure(None, new, "const A=B+1\nconst B=C\nconst C=1\n_r(): _=word(A)\n")
    for ty in ("Fn() uint", "?uint", "[]byte", "str", "bytes", "(int,uint)", "byte[2]"):
        _denied(old, new, f"_read(x {ty}): _=x as uint\n", "mem")
    for source in (
        "struct R: n uint\n_read(x R): _=uint(x)",
        "enum Choice: Empty, Value(uint)\n_read(x Choice): _=x as byte",
        "_read(x *byte): _=bool(x)",
        "_read(x uint): _=x as bytes",
        "_read(s str): _=uint(s[..])",
        "_read():\n f=|| 1\n _=f as uint",
        "score(): 1\n_read(): _=score as fn()",
        "score() uint!bad: fail bad\n_read(): _=score as fn() uint!other",
    ):
        _denied(old, new, source + "\n", "mem")
    _denied(None, new, "score(f bool):\n if f: return uint(1)\n byte(2)\n_read(): _=score as fn(bool) byte\n", "mem")
    _pure(None, new, """import std/str
enum Kind: First, Last
struct Item: n uint
const DATA byte[_]=[1,2]
score(): 1
keep<T>(x T) T: x
_read(x Kind,p *byte,it Item,cb Fn() uint,b *Buf):
 _=byte(x)
 _=Kind.Last as uint
 _=Kind.Last as ?Kind
 _=uint(p)
 _=it as Item
 _=cb as ?Fn() uint uses io
 _=bool(it.n)
 _=uint(str.count("aba","a"))
 _=byte(popcnt(it.n))
 _=b as ?str
 _=DATA as byte[2]
 _=keep(DATA) as []byte
 _=score as fn() uint
 _=keep<uint> as fn(uint) uint
 _=(|| {_=1}) as fn()
""")
    for name in ("popcnt", "sizeof"):
        source = f"import facade: {name}\n_read(): _=byte({name}(7))\n"
        for want, body in (("pure", "uint: x"), ("mem", "Item: Item{x}")):
            helper = f"struct Item: n uint\n{name}(x uint) {body}\n"
            rc, data = _run(new, source, "mem", True, "mem", helper, f"pub import helper: {name}\n")
            _require(rc == 0 and data["pkgs"][0]["uses"] == want, (helper, rc, data))
    # Package summaries run on parsed files before the E124 array type check.
    data = "const DATA=[byte(1),byte(2)]\n"
    for use in ("DATA as bytes", "DATA as []byte", "DATA[..] as []byte"):
        _denied(old, new, data + "_read(): _=" + use + "\n", "mem", compile_check=False)
    _pure(None, new, data + "_read():\n a=DATA\n _=a as []byte\n _=DATA as str\n", compile_check=False)


def _address_effects(old: Path | None, new: Path):
    # Optional injection is pure only when the payload already has the target type.
    data = "const DATA byte[2]=[1,2]\n"
    for source in (
        "_read(x uint): _=x as fn()",
        "_read(cb fn()): _=cb as uint",
        "_read(cb fn(u32) int): _=cb as fn(int) int",
        "_read(p *byte): _=p as ?fn()",
        "_read(p *byte): _=p as ?const *byte",
        "_read(s str): _=s as ?[]byte",
        "_read(s []byte): _=s[..] as ?[]uint",
        "get<T>(f fn() T) T: f()\n_read(f fn() *byte): _=get(f)[0]",
        "take(p *byte) *byte: p\napply<T>(f fn(*byte) T,p *byte) T: f(p)\n_read(p *byte): _=apply(take,p)[0]",
        "struct Item<T>: p T\nstruct Box<T>: item *T\n_read(b Box<Item<*byte>>):\n with b.item\n _=p[0]",
        "import std/vec as v\n_read(p *byte):\n a=v.filled(val=p,n=2)\n _=(&a)[0][0]",
        "first<T>(a const []T) T: a[0]\n_read(a *Vec<const *byte>): _=first(a)[0]",
        "import std/vec as v\n_read():\n b=v.new<word>()\n _=b[..] as []byte",
        data + "_read(): _=DATA as bytes",
        data + "_read(): _=DATA[..] as []byte",
        data + "_read(): _=(&DATA[0]) as *byte",
        "_read():\n x=(1,2)\n _=(&x)[0]",
        "enum E: A, B\n_read():\n x=E.A\n _=(&x)[0]",
        "_read():\n x=|| 3\n _=(&x)[0]",
        "packed struct P: tag byte, x uint\n_read(p P): _=&p.x",
        "packed struct P: tag byte, x uint\n_read(p *P):\n with p\n _=&x",
        "struct H: x uint\npacked struct P: h H\n_read(p P): _=&p.h.x",
    ):
        _denied(old, new, source + "\n", "mem")

    # Copying an array gives it fresh storage. An indirect field has its own alignment.
    _pure(None, new, data + """struct H: x uint
packed struct P: tag byte, h *H
f(): _=0
_read(p P,b *byte,cb fn()):
 _=(&p.tag) as *byte
 _=&p.h.x
 _=b as ?*u8
 _=none as ?*uint
 _=cb as ?fn()
 g=f
 _=g as fn()
 _=DATA as const []byte
 a=DATA
 _=a as []byte
""")
    _pure(None, new, """import std/str as s
import std/vec as v
first<T>(a const []T) T: a[0]
_read(p *s.Buf,q *v.Vec<byte>,f fn(byte),items []byte):
 _=first(p) as ?byte
 _=first("abc") as ?byte
 _=p as const *Buf
 _=q as const *Vec<u8>
 _=f as ?fn(u8)
 _=items[..] as ?[]u8
 b=s.buf_new()
 a=v.new<byte>()
 _=(&b)[..0]
 _=(&a)[..0]
""")


def _payload_effects(old: Path | None, new: Path):
    # A match binds fields in declaration order even when the constructor names them.
    for source in (
        "enum Page: Byte(*byte), Text(str)\n_read(v Page):\n match v:\n  .Byte(p): _=p[0]\n  .Text(s): _=s[0]",
        "enum Item<T>: Take(T), Copy(T)\n_read(v Item<*byte>):\n match v:\n  .Take(p) | .Copy(p): _=p[..1]",
        "enum Item<T>: Take(T), Copy(T)\n_read(p *byte):\n x=Item.Copy(p)\n match x:\n  .Take(q): _=q[0]\n  _: _=0",
        "enum Item<T>: Pair(data T,n uint)\n_read(p *byte):\n x=Item.Pair(n=0,data=p)\n"
        " match x:\n  Item.Pair(q,i): _=q[i]",
        "enum Item<T>: Take(T)\n_read(p *byte):\n match Item<*byte>.Take(p):\n  .Take(q): _=q+1",
        "first<T>(a []T) T: a[0]\n_read(a []*byte): _=first(a)[0]",
        "struct Inner: p *byte\nstruct Outer: p []byte, child Inner\nOuter._read() byte:\n with self.child\n p[0]",
    ):
        _denied(old, new, source + "\n", "mem")

    # Grant the outer pointer separately. The opened slice still has to pass --allow-effects pure.
    opened = """struct Inner: p []byte
struct Outer: p *byte, child Inner
Outer._read() byte:
 with self.child
 p[0]
"""
    rc, data = _run(new, opened, check_first=True, effect="mem")
    _require(rc == 0 and data["pkgs"][0]["uses"] == "pure", (opened, rc, data))

    _pure(None, new, """enum Item<T>: Take(T), Empty
first<T>(a []*T) *T: a[0]
_bounded(a []*Buf,items []byte,n uint):
 _=first(a)[0]
 for i..n:
  j=i
  _=(&j) as const *uint
 x=Item.Take(items)
 match x:
  .Take(q): _=q[0]
  .Empty: _=0
""")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--old", type=Path, default=None)
    args = parser.parse_args()
    old = args.old.resolve() if args.old is not None else None
    new = args.qq.resolve()

    _pointer_effects(old, new)
    _index_effects(old, new)
    _view_effects(old, new)
    _value_casts(old, new)
    _address_effects(old, new)
    _payload_effects(old, new)
    pkg_audit_callable.check(old, new, _denied, _pure, _run, _require)

    # Package summaries run before the checker rejects these conditions,
    # inferred record names, stores and private SDK references.
    client = "import std/http_tls\n_maybe() ?http_tls.Client: http_tls.client()\n"
    for body in (
        "_f():\n if _maybe(): return",
        "_f():\n if false: return\n elif _maybe(): return",
        "struct Entry<T>: item T\n_f(): _=Entry{item=_maybe()}",
        "_f(p *?http_tls.Client): *p=none",
        "struct S: c ?http_tls.Client\n_f(p *S): p.c=none",
        "_f(items []?http_tls.Client): items[0]=none",
    ):
        _denied(old, new, client + body + "\n", "io", compile_check=False)
    for module, member in (("xml_decl", "entities"), ("_tar_names", "new"), ("_http_message", "index")):
        _denied(old, new, f"import std/{module} as sdk\n_f(): _=sdk.{member}\n", "io", compile_check=False)

    # 1. Previously missing host-effectful stdlib modules (metal, testing, web ABI, internal fs/sync/window modules).
    _denied(old, new, 'import std/metal\ntest "metal": _ = metal.available()\n', "io state sync")
    _denied(old, new, 'import std/metal\ntest "metal_lit":\n m = metal.MetalCtx{}\n m.close()\n', "io state")
    _denied(old, new, 'import std/testing\ntest "t": testing.ok(true, "ok")\n', "io")
    _denied(old, new, 'import std/testing: eq_u\ntest "t": eq_u(1, 1, "eq")\n', "io")
    _denied(old, new, 'import std/testing.*\ntest "t": contains("ab", "a", "c")\n', "io")
    _denied(old, new, 'import std/webgl_abi\ntest "gl": _ = webgl_abi.open(0, 0, 0)\n', "io mem")
    _denied(old, new, 'import std/webaudio_abi\ntest "au": webaudio_abi.context_release(0)\n', "io mem")
    _denied(old, new, 'import std/fs_at\ntest "fsat": _ = fs_at.supported()\n', "io", compile_check=False)
    _denied(old, new, 'import std/_fs_mkdir as fs_mkdir\ntest "fsmkdir": fs_mkdir.fallback("a") !_: {}\n', "io", compile_check=False)
    _pure(None, new, 'import std/fs_ops\ntest "fsops": _ = fs_ops.ok_path("a")\n', compile_check=False)
    _denied(old, new, 'import std/fs_walk\ntest "fswalk": _ = fs_walk.walk_each_impl\n', "io", compile_check=False)
    _denied(old, new,
        'import std/window_macos\ntest "wmac": _ = window_macos.available()\n', "io state sync", compile_check=False)
    _denied(old, new, 'import std/sync_pool\ntest "spool": _ = sync_pool.run\n', "mem sync", compile_check=False)

    # 2. Previously missing raw-pointer (mem) top-level functions in mixed modules.
    _denied(old, new, 'import std/bytes\ntest "b":\n a byte[8]\n _ = bytes.r_u64_le(a.ptr, 0)\n', "mem")
    _denied(old, new, 'import std/bytes\ntest "b":\n a byte[8]\n bytes.w_u64_le(a.ptr, 0, 1)\n', "mem")
    _denied(old, new, 'import std/bytes: r_u16_be\ntest "b":\n a byte[2]\n _ = r_u16_be(a.ptr, 0)\n', "mem")
    _denied(old, new, 'import std/cell\ntest "c": _ = cell.sync_cell(1 as uint)\n', "mem")
    _denied(old, new, 'import std/cell\ntest "c":\n c = cell.SyncCell<uint>{}\n _ = c.as_ptr()\n', "mem")
    _denied(old, new, 'import std/cell\ntest "c":\n c cell.SyncCell<uint>\n _ = c.as_const_ptr()\n', "mem")
    _denied(old, new, 'import std/crypto\ntest "cr":\n a byte[4]\n out byte[32]\n crypto.sha256(a.ptr, 0, out.ptr)\n', "mem")
    _denied(old, new, 'import std/crypto\ntest "cr":\n a byte[8]\n crypto.ct_zero(a.ptr, 8)\n', "mem")
    _denied(old, new, 'import std/crypto\ntest "cr":\n a byte[8]\n b byte[8]\n _ = crypto.ct_eq(a.ptr, b.ptr, 8)\n', "mem")
    _denied(old, new, 'import std/sort\ntest "s":\n a uint[2] = [2, 1]\n sort.sort_u64(a.ptr, 2)\n', "mem")
    _denied(old, new, 'import std/sort\ntest "s":\n a uint[2] = [1, 2]\n _ = sort.binary_search_u64(a.ptr, 2, 1)\n', "mem")

    # 3. Host-effectful methods and constructors on mixed modules.
    _denied(old, new, 'import std/bufio\ntest "io":\n r = bufio.reader_stdin()\n _ = r.peek_byte() !_: none\n', "io")
    _denied(old, new, 'import std/bufio\ntest "io":\n w = bufio.writer_stdout()\n w.flush() !_: {}\n', "io")
    _denied(old, new, 'import std/bufio\ntest "io":\n r = bufio.reader_str("")\n _ = r.read_byte() !_: none\n', "io")
    _denied(old, new,
        'import std/bufio\ntest "cleanup":\n r = bufio.reader_str("hi")\n _ = r.buffered()\n'
        ' _ = r.eof()\n', "io")
    _denied(old, new, 'import std/bufio\ntest "temporary": _ = bufio.reader_str("hi").buffered()\n', "io")
    _denied(old, new, 'import std/bufio\ntest "io":\n r = bufio.reader_str("a\\n")\n _ = r.read_line() !_: none\n', "io")
    _denied(old, new, 'import std/mock\ntest "io":\n f = mock.live_fs()\n _ = f.exists("/tmp")\n', "io")
    _denied(old, new, 'import std/mock\ntest "io":\n f = mock.LiveFs{}\n _ = f.exists("/tmp")\n', "io")
    _denied(old, new, 'import std/mock\ntest "clk":\n c = mock.live_clock()\n _ = c.now()\n', "io")
    _denied(old, new, 'import std/mock\ntest "clk":\n c mock.LiveClock\n _ = c.now()\n', "io")
    _denied(old, new, 'import std/str\ntest "mem":\n sb = str.buf_new()\n b byte[4]\n sb.push_hex_bytes(b.ptr, 0)\n', "mem")
    _denied(old, new, 'import std/rand\ntest "mem":\n rng = rand.rng(1)\n a uint[2]\n rng.shuffle_u64(a.ptr, 2)\n', "mem")
    _denied(old, new, 'import std/crypto\ntest "mem":\n h = crypto.sha256_init()\n b byte[32]\n h.update(b.ptr, 0)\n', "mem")
    _denied(old, new, 'import std/crypto\ntest "mem":\n h = crypto.sha256_init()\n b byte[32]\n h.finish(b.ptr)\n', "mem")
    _denied(old, new, 'import std/time\ntest "io":\n t = time.Instant{ns=0}\n _ = t.elapsed()\n', "io")
    _denied(old, new, 'import std/tls13\nimport std/str\ntest "io":\n ch = tls13.client_new("example.com", tls13.GROUP_X25519)\n _ = ch.start() !_: str.buf_new()\n', "io")
    _denied(old, new, 'import std/tls13\nimport std/str\ntest "io":\n sh = tls13.server_new()\n _ = sh.accept("") !_: str.buf_new()\n', "io")
    _denied(old, new, 'import std/uuid\ntest "io":\n clk = uuid.v7_clock()\n _ = clk.next() !_: uuid.nil()\n', "io")
    _denied(old, new, 'import std/uuid\ntest "io":\n clk = uuid.v7_clock()\n _ = clk.next_at(1) !_: uuid.nil()\n', "io")
    _denied(old, new, 'import std/context\ntest "sync":\n bg = context.background()\n bg.cancel()\n', "sync")
    _denied(old, new, 'import std/context\ntest "io":\n bg = context.background()\n _ = bg.remaining()\n', "io sync")
    _denied(old, new, 'import std/context\ntest "iosync":\n bg = context.background()\n _ = bg.done()\n', "io sync")
    _denied(old, new,
        'import std/context\nimport std/time\ntest "sync":\n bg = context.background()\n'
        ' dl = context.with_deadline(&bg, time.Instant{ns=9})\n _ = dl.deadline()\n', "sync")
    _denied(old, new,
        'import std/http\nimport std/net\ntest "http":\n'
        ' c = http.conn_new(net.TcpStream{fd=-1})\n _ = c.poll_read(0)\n', "io net")
    _denied(old, new, 'import std/http\ntest "http":\n s = http.Server{}\n _ = s.poll_accept(0)\n', "io net")
    _denied(old, new, 'import std/h2\ntest "h2":\n c = h2.H2Conn{}\n c.close()\n', "io net")

    # 4. Direct struct literal, zero-init, and wrapper-struct bypasses on host types.
    _denied(old, new, 'import std/fs\ntest "fs":\n f = fs.File{fd=1, open=true}\n _ = f.write("x") !_: 0\n', "io")
    _denied(old, new, 'import std/fs: File\ntest "fs":\n f File\n f.fd = 1\n f.open = true\n _ = f.write("x") !_: 0\n', "io")
    _denied(old, new, 'import std/fs\nstruct W: f fs.File\ntest "fs":\n w = W{}\n w.f.fd = 1\n w.f.open = true\n _ = w.f.write("x") !_: 0\n', "io")
    _denied(old, new, 'import std/mock\nstruct W: f mock.LiveFs\ntest "mock":\n w = W{}\n _ = w.f.exists("/tmp")\n', "io")
    _denied(old, new, 'import std/net\ntest "net":\n s = net.TcpStream{fd=3, open=true}\n s.close()\n', "io")

    # 5. Parameter default expression using newly classified APIs (parser-level audit, like bench/test_pkg_audit.py).
    _denied(old, new,
        'import std/metal\nprobe(ok bool = metal.available()) bool: ok\n', "io state sync", compile_check=False)
    _denied(old, new, 'import std/time\nprobe(d time.Dur = time.Instant{ns=0}.elapsed()) time.Dur: d\n', "io", compile_check=False)

    # The first entry builds a seeded name index. Finishing an empty writer never builds it.
    for write in ('add_file("a","b")', 'add_dir("a")'):
        _denied(None, new, f"import std/tar\n_f()!badtar:\n w=tar.writer_new()\n w.{write}?\n", "io")
    _pure(None, new, "import std/tar\n_f():\n w=tar.writer_new()\n _=w.finish()\n")
    decode = "import std/serde_map\nimport std/serde\n"
    call = "_f(s str)!serde.SerdeErr: _=serde_map.from_json<{}>(s)?\n"
    _pure(None, new, decode + "enum State: one,two\n" + call.format("(State,bool)"))
    mapped = decode + "import std/owned_map\n" + call.format("(uint,owned_map.OwnedStrMap<bool>)")
    _denied(None, new, mapped, "io")

    # The grant filter and the lock summary see the same lexical binding.
    _pure(None, new, "_read(p const *uint) uint: *p\n_write(p *uint, n uint): *p=n\n")
    for expr in ("p[0]", "p[..1].len"):
        _denied(None, new, f"_read(p *uint) uint: {expr}\n", "mem")
    _denied(None, new, "_read(p *uint) uint!bad(uint): fail bad(trust { *p })\n", "mem trust")
    _denied(None, new, "_read(p *uint) uint!bad(uint): fail bad(trust { p[0] })\n", "mem trust")
    _denied(None, new, "_read(n uint) uint!bad(uint):\n n>0 else fail bad(sys_hash_seed())\n n\n", "io")
    _pure(None, new, "import std/mem as self\nstruct Row: n int\nRow.cmp(a,b,n uint) int: self.n\n"
                     "Row.read() int:\n f=|| self.cmp(0,0,0)\n f()\n")
    _pure(None, new, "struct Op: n uint\nOp.load(x uint) uint: n+x\nOp.apply() uint: load(3)\n")
    _pure(None, new, "import std/time\nstruct Meter: n uint\nMeter.elapsed() uint: n\n_read(x *Meter) uint: x.elapsed()\n")
    _denied(None, new, "struct Read: p *uint\n_read(use r Read) uint: p[0]\n", "mem")
    _pure(None, new, "import std/mem\n_f(load Fn(uint) uint) uint: load(mem.align(7,1))\n")
    _pure(None, new, "_read(a [1]uint,b []uint,v *Vec<uint>) uint: a[0]+b[0]+v[0]+b[..1].len\n")

    # 6. Pure counterparts in every mixed module MUST stay strictly pure!
    _pure(old, new, 'import std/bytes\ntest "pure":\n a byte[8]\n _ = bytes.read_u64_le(a[..], 0)\n bytes.write_u64_le(a[..], 0, 7)\n')
    _pure(old, new, 'import std/cell\ntest "pure":\n c = cell.new(5 as uint)\n c.set(9)\n _ = c.get()\n')
    _pure(old, new, 'import std/crypto\ntest "pure":\n _ = crypto.sha256_bytes("abc")\n _ = crypto.ct_eq_str("a", "a")\n')
    _pure(old, new, 'import std/sort\ntest "pure":\n a uint[2] = [2, 1]\n sort.slice_u64(a[..])\n')
    _pure(old, new, 'import std/str\ntest "pure":\n sb = str.buf_new()\n sb.push("ok")\n _ = sb.as_str()\n')
    _pure(old, new, 'import std/rand\ntest "pure":\n r = rand.rng(7)\n _ = r.next()\n a uint[2] = [1, 2]\n r.shuffle(a[..])\n')
    _pure(old, new, 'import std/testing\n_cb(b []byte): _ = b.len\ntest "pure": testing.fuzz_bytes(1, 2, 4, _cb)\n')
    _pure(old, new, 'import std/mock\ntest "pure":\n m = mock.mem_fs()\n _ = m.file_count()\n c = mock.clock()\n c.advance_ms(5)\n')
    _pure(old, new,
        'import std/http\nimport std/str\ntest "pure":\n b = str.buf_new()\n'
        ' _ = http.parse_req_buf(b, 64) !_ { return }\n _ = http.status_text(200)\n')
    _pure(old, new, 'import std/h2\ntest "pure":\n cfg = h2.default_config()\n _ = h2.fingerprint(&cfg)\n _ = h2.preface()\n')
    _pure(old, new, 'import std/tls13\ntest "pure":\n tr = tls13.transcript_new()\n tr.update("abc")\n _ = tls13.ee_ok("")\n')
    _pure(old, new, 'import std/uuid\ntest "pure":\n _ = uuid.parse("00000000-0000-0000-0000-000000000000")\n _ = uuid.v5_str(uuid.ns_dns(), "example.com")\n')
    _pure(old, new, 'import std/time\ntest "pure":\n a = time.Instant{ns=1}\n b = time.Instant{ns=5}\n _ = b.since(a)\n')

    print("PASS package audit completeness across stdlib modules, constructors, types and methods")


if __name__ == "__main__":
    main()
