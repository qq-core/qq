#!/usr/bin/env python3
"""Preserve the selected package when two imports share a checked module."""

import argparse
import tempfile
from pathlib import Path

from test_pkg_audit import _expect, _report
from pkg_audit_fixture import AuditProject as Project

ROOT = Path(__file__).resolve().parents[1]
HELPER = """struct R: x uint
make() R: R{1}
safe(p *uint) uint: *p
R.read(p *uint) uint uses mem: p[0]
read_t<T>(p *T) T uses mem: p[0]
struct Guard: x uint
Guard.close(): trust { _=x }
maybe(p *uint) ?R: if *p==0: none else: make()
"""


def packages(p, through):
    outer = p.base / "outer"
    bridge = outer / "bridge"
    leaf = bridge / "leaf"
    leaf.mkdir(parents=True)
    for pkg in (outer, bridge, leaf):
        deps = '[deps]\nleaf={path="leaf"}\n' if through and pkg == bridge else ""
        (pkg / "qq.toml").write_text(f'name="{pkg.name}"\nversion="1.0.0"\n' + deps)
        (pkg / "lib.qq").write_text("unused() uint: 0\n")
    (leaf / "helper.qq").write_text(HELPER)
    doc = 'name="app"\n[deps]\nbridge={path="../outer/bridge"}\n'
    if not through:
        doc += 'outer={path="../outer"}\nleaf={path="../outer/bridge/leaf"}\n'
    doc += '[allow-unsafe]\nbridge=["all"]\nleaf=["all"]\n'
    p.doc.write_text(doc if through else doc + 'outer=["all"]\n')
    main = p.src / "main.qq"
    if through:
        main.write_text("import bridge\nmain() uint uses mem { x=9; bridge.read(&x) }\n")
        return bridge / "lib.qq"
    return main


def check_rows(p, expected, source):
    rows = p.run("pkg-audit")
    actual = [(row["package"], row["capability"], site["file"], site["line"], site["function"])
              for row in rows for site in row["required_by"]]
    if actual != sorted(expected):
        raise AssertionError((source, actual, expected))
    return rows


def verify(p, through):
    program = packages(p, through)
    first = 'import "./leaf/helper.qq" as a' if through else "import bridge/leaf/helper as a"
    imports = [first, "import leaf/helper as b"]
    entry = "read(p *uint) uint uses mem:" if through else "main() uint uses mem:\n x=9\n p=&x"
    # The third mount is used safely. A join of a and b must never charge it.
    if not through:
        imports.append("import outer/bridge/leaf/helper as c")
        entry += "\n _=c.safe(p)"
    base = entry + "\n _=a.safe(p)+b.safe(p)\n "
    ready = False
    for body, function, line, routes in [
        ("b.make().read(p)", "R.read", 4, "b"),
        ("w=(a.make(),(a.make(),b.make()))\n w.1.1.read(p)", "R.read", 4, "b"),
        ("w=[a.make(),b.make()]\n w[1].read(p)", "R.read", 4, "b"),
        ("w=if *p>0: (a.make(),b.make()) else: (b.make(),b.make())\n w.1.read(p)", "R.read", 4, "b"),
        ("f=|| { r=b.make(); r }\n f().read(p)", "R.read", 4, "b"),
        ("f=|| { if *p==3: return a.make(); b.make() }\n f().read(p)", "R.read", 4, "ab"),
        ("f=|| { *p==3 else return a.make(); b.make() }\n f().read(p)", "R.read", 4, "ab"),
        ("make=b.make\n f=|| { make() }\n f().read(p)", "R.read", 4, "b"),
        ("if false: b.make().read(p) else: a.safe(p)", "", 0, ""),
        ("r=b.make()\n r.read(p)", "R.read", 4, "b"),
        ("r=a.make()\n r=b.R{4}\n r.read(p)", "R.read", 4, "b"),
        ("r=if false: a.make() else: b.make()\n r.read(p)", "R.read", 4, "b"),
        ("r=if *p==4: a.make() else: b.make()\n r.read(p)", "R.read", 4, "ab"),
        ("r=a.make()\n if *p==4 {r=b.make();return 0}\n r.read(p)", "R.read", 4, "a"),
        ("r=a.make()\n if *p==4: r=b.make()\n else: r=b.make()\n r.read(p)", "R.read", 4, "b"),
        ("r,s=(a.make(),b.make())\n _=r.x\n s.read(p)", "R.read", 4, "b"),
        ("r=a.make()\n for i..0 { _=r.read(p); r=b.make() }\n r.x", "", 0, ""),
        ("r=a.make()\n for i..1 { _=r.read(p); r=b.make() }\n r.x", "R.read", 4, "a"),
        ("r=a.make()\n for i..2 { _=r.read(p); r=b.make() }\n r.x", "R.read", 4, "ab"),
        ("r=a.make()\n for i..2 { r=b.make(); _=r.read(p) }\n r.x", "R.read", 4, "b"),
        ("r=a.make()\n for i..2 { _=r.read(p); r=b.make(); break }\n r.x", "R.read", 4, "a"),
        ("r=a.make()\n for i..2 { _=r.read(p); r=b.make(); continue }\n r.x", "R.read", 4, "ab"),
        ("r=a.make()\n for i..2 { *p==0 else break; r=b.make() }\n r.read(p)", "R.read", 4, "ab"),
        ("r=a.make()\n for i..2 { _=r.read(p); r=b.make(); *p==0 else continue; r=a.make() }\n r.x", "R.read", 4, "ab"),
        ("r=a.make()\n for i..2 { if *p==0 { r=b.make(); break }; return 0 }\n r.read(p)", "R.read", 4, "b"),
        ("r=a.make()\n for i..2 { _=r.read(p); for j..2 { r=b.make(); break } }\n r.x", "R.read", 4, "ab"),
        ("r=a.make()\n for i..*p { r=b.make() }\n r.read(p)", "R.read", 4, "ab"),
        ("r=a.make()\n while r.read(p)!=0 { r=b.make() }\n r.x", "R.read", 4, "ab"),
        ("r,s=(a.make(),b.make())\n for i..1001 { r,s=(s,r) }\n r.read(p)", "R.read", 4, "b"),
        ("a.R{4}.read(p)", "R.read", 4, "a"),
        ("a.make().read(p)+b.make().read(p)", "R.read", 4, "ab"),
        ("f=b.read_t<uint>\n f(p)", "read_t<uint>", 5, "b"),
        ("use g=b.Guard{1}\n g.x", "Guard.close", 7, "b"),
        ("g=b.Guard{1}\n drop_val(&g)\n 0", "Guard.close", 7, "b"),
    ]:
        for order in (imports, imports[::-1]):
            text = "\n".join(order) + "\n" + base + body + "\n"
            program.write_text(text)
            if through or not ready:
                p.run("sync")
                ready = True
            p.run("check")
            capability = "trust" if function == "Guard.close" else "mem"
            expected = []
            for alias, package, path in [("a", "bridge", "leaf/helper.qq"), ("b", "leaf", "helper.qq")]:
                if alias in routes:
                    expected.append((package, capability, path, line, f"helper.{function}"))
            if through and "b" in routes and capability == "mem":
                call = "f=b" if function == "read_t<uint>" else ".read(p)"
                at = next(i for i, source in enumerate(text.splitlines(), 1) if call in source)
                expected.append(("bridge", "mem", "lib.qq", at, "bridge.read"))
            rows = check_rows(p, expected, text)

    # A read-only audit must leave ordinary grant enforcement intact.
    p.doc.write_text(p.doc.read_text().split("[allow-unsafe]")[0])
    p.run("check", fail=("[allow-unsafe]",))
    denied = p.run("pkg-audit")
    if denied != rows:
        raise AssertionError((rows, denied))
    p.run("check", fail=("[allow-unsafe]",))


_RECEIVER_IMPORTS = """import bridge/leaf/helper as a
import leaf/helper as b
import outer/bridge/leaf/helper as c
present(p *uint) ?uint: if *p==9: 1 else: none
"""


def check_receiver(p, body, routes):
    mounts = (("a", "bridge", "leaf/helper.qq"), ("b", "leaf", "helper.qq"),
              ("c", "outer", "bridge/leaf/helper.qq"))
    expected = [(package, "mem", path, 4, "helper.R.read") for alias, package, path in mounts if alias in routes]
    check_rows(p, expected, body)


def short_circuit(p):
    program = packages(p, False)
    header = _RECEIVER_IMPORTS + """type Input=empty|stop
fall(p *uint) uint!Input:
 if *p==0: fail empty
 if *p==1: fail stop
 7
read(p *uint) uint uses mem:
 _=a.safe(p)+b.safe(p)+c.safe(p)
 r=a.make()
 """
    # A returning operand can change the receiver, but only a path that
    # reaches the final call may contribute an origin there.
    for i, (body, routes) in enumerate([
        ("_=*p in (9,(if true { r=b.make(); 2 } else: 0))", "ab"),
        ("_=*p in (9,(trust { r=b.make(); return 0; 2 }))", "a"),
        ("_=8>*p>(if true { r=b.make(); 2 } else: 0)", "ab"),
        ("_=8>*p>(if true { r=b.make(); 2 } else: 0)>(trust { r=c.make(); return 0; 1 })", "ab"),
        ("_=(*p!=9)&&(if true { r=b.make(); true } else: false)", "ab"),
        ("_=(*p!=9)&&(trust { r=b.make(); return 0; true })", "a"),
        ("_=(*p==9)||(if true { r=b.make(); false } else: true)", "ab"),
        ("_=(*p==9)||(trust { r=b.make(); return 0; false })", "a"),
        ("_=present(p) ?? (if true { r=b.make(); 2 } else: 0)", "ab"),
        ("_=present(p) ?? (trust { r=b.make(); return 0; 2 })", "a"),
        ("_=fall(p) catch {empty: {r=b.make(); 2}; stop: 3}", "ab"),
        ("_=fall(p) catch {empty: {r=b.make(); return 0; 2}; stop: 3}", "a"),
        ("_=9 in (9,(if true { r=b.make(); 2 } else: 0))", "a"),
        ("_=true&&(if true { r=b.make(); true } else: false)", "b"),
    ]):
        program.write_text(header + body + "\n r.read(p)\n")
        if i == 0:
            p.run("sync")
        p.run("check")
        check_receiver(p, body, routes)


def guarded_routes(p):
    program = packages(p, False)
    header = _RECEIVER_IMPORTS + """enum State: Go(uint), Done
read(p *uint) uint uses mem:
 _=a.safe(p)+b.safe(p)+c.safe(p)
 r=a.make()
 """
    land = "(*p!=9)&&(if true { r=b.make(); true } else: false)"
    lor = "(*p!=9)||(if true { r=b.make(); false } else: true)"
    for i, (body, routes) in enumerate([
        # Release can skip a check. Debug also checks the last boundary and the binding on continue.
        ("for i..0 inv (if true { r=b.make(); true } else: true): return 0\n r.read(p)", "ab"),
        ("for i..*p inv (if true { r=b.make(); true } else: true): return 0\n r.read(p)", "ab"),
        ("seed ?a.R=r\n while x=seed inv x.read(p)>0:\n  if *p==0: break\n  x=b.make()\n  continue\n 0", "ab"),
        # The first test is true. The next one exits the loop.
        ("state=State.Go(1)\n while (match state { .Go(_): true, _: false }): state=State.Done\n r.read(p)", "a"),
        (f"while {land}: return r.read(p)\n 0", "b"),
        (f"while {lor}: return 0\n r.read(p)", "b"),
        (f"while {land} {{ r=c.make(); continue }}\n r.read(p)", "ac"),
        (f"if {land}: return r.read(p)\n 0", "b"),
        (f"if {land}: return 0\n r.read(p)", "a"),
        (f"if {lor}: return r.read(p)\n 0", "a"),
        (f"if {lor}: return 0\n r.read(p)", "b"),
        (f"if !({lor}): return r.read(p)\n 0", "b"),
        (f"if {land}: return 0\n elif true: return r.read(p)\n 0", "a"),
        ("if *p==0: return 0\n elif trust { r=b.make(); *p==1 }: return 0\n r.read(p)", "b"),
        (f"{land} else return 0\n r.read(p)", "b"),
        (f"{land} else return r.read(p)\n 0", "a"),
        ("if *p in (9,(if true { r=b.make(); 2 } else: 0)): return 0\n r.read(p)", "b"),
        ("if 8>*p>(if true { r=b.make(); 2 } else: 0): return r.read(p)\n 0", "b"),
    ]):
        program.write_text(header + body + "\n")
        if i == 0:
            p.run("sync")
        p.run("check")
        check_receiver(p, body, routes)


def optional_values(p):
    program = packages(p, False)
    header = _RECEIVER_IMPORTS + """read(p *uint) uint uses mem:
 _=a.safe(p)+b.safe(p)+c.safe(p)
 """
    for i, (body, routes) in enumerate([
        ("((b.make() as ?b.R) ?? a.make()).read(p)", "b"),
        ("((b.maybe(p) as ?b.R) ?? a.make()).read(p)", "ab"),
        ("((trust { v=b.maybe(p); v }) ?? b.make()).read(p)", "b"),
        ("((if *p!=0: b.maybe(p) else: none) ?? a.make()).read(p)", "ab"),
        ("(none ?? b.make()).read(p)", "b"),
        ("_=none ?? (trust { return 0; 1 })\n b.make().read(p)", ""),
        ("(b.maybe(p) ?? (trust { return 0; a.make() })).read(p)", "b"),
        # A fallback can reassign the local that supplied the left operand.
        ("r=b.maybe(p)\n (r ?? (trust { r=c.maybe(p); a.make() })).read(p)", "ab"),
        ("r=b.maybe(p)\n r??=a.make()\n if s=r: return s.read(p)\n 0", "ab"),
        ("r ?b.R=none\n r??=a.make()\n if s=r: return s.read(p)\n 0", "a"),
        ("r=b.maybe(p)\n r??=trust { return 0; a.make() }\n if s=r: return s.read(p)\n 0", "b"),
        ("r=b.make()\n x=present(p)\n x??=if true {r=a.make(); 3} else: 2\n r.read(p)", "ab"),
        ("r=b.make()\n x=present(p)\n x??=trust {r=a.make(); return 0; 3}\n r.read(p)", "b"),
    ]):
        program.write_text(header + body + "\n")
        if i == 0:
            p.run("sync")
        p.run("check")
        check_receiver(p, body, routes)


def diamond(p):
    program = packages(p, False)
    (p.src / "left.qq").write_text("pub import bridge/leaf/helper: make\n")
    (p.src / "right.qq").write_text("pub import leaf/helper: make\n")
    (p.src / "facade.qq").write_text("pub import left: make\npub import right: make\n")
    program.write_text("""import facade
import outer/bridge/leaf/helper as c
main() uint uses mem { x=9; p=&x; c.safe(p)+facade.make().read(p) }
""")
    p.run("sync")
    p.run("check")
    check_rows(p, [("bridge", "mem", "leaf/helper.qq", 4, "helper.R.read"),
                   ("leaf", "mem", "helper.qq", 4, "helper.R.read")], program.read_text())


def callbacks(p):
    program = packages(p, True)
    imports = 'import "./leaf/helper.qq" as a\nimport leaf/helper as b\n'
    entry = "read(p *uint) uint uses mem:\n _=a.safe(p)+b.safe(p)\n "
    typed = "apply(f fn() b.R,p *uint) uint uses mem: f().read(p)\n"
    for extra, body, labels in [
        ("", "r=b.make()\n h=|| { r.read(p) }\n h()", [("<lambda@6:4>", 6), ("read", 7)]),
        ("", "make=b.make\n h=|| { make().read(p) }\n h()", [("<lambda@6:4>", 6), ("read", 7)]),
        ("", "r=b.make()\n f=|| { h=|| { r.read(p) }; h() }\n f()",
         [("<lambda@6:4>", 6), ("<lambda@6:11>", 6), ("read", 7)]),
        (typed, "apply(b.make,p)", [("apply", 3)]),
        ("build() b.R: b.make()\n", "f=build\n f().read(p)", [("read", 7)]),
        ("copy<T>(r T) T: r\n", "copy(b.make()).read(p)", [("read", 6)]),
        ("struct Item: r b.R\n", "item=Item{b.make()}\n item.r.read(p)", [("read", 7)]),
        ("build() (uint,b.R): (1,b.make())\n", "n,r=build()\n r.read(p)+n", [("read", 7)]),
        ("build() ?b.R: b.make()\n", "r=build() else return 0\n r.read(p)", [("read", 7)]),
        ("build() ?b.R: b.make()\n", "if r=build(): return r.read(p)\n 0", [("read", 6)]),
        ("build() ?b.R: b.make()\n", "if false: return 0\n elif r=build(): return r.read(p)\n 0", [("read", 7)]),
        ("build() ?b.R: b.make()\n", "while r=build(): return r.read(p)\n 0", [("read", 6)]),
    ]:
        program.write_text(imports + extra + entry + body + "\n")
        p.run("sync")
        p.run("check")
        expected = [("bridge", "mem", "lib.qq", line, f"bridge.{name}") for name, line in labels]
        expected.append(("leaf", "mem", "helper.qq", 4, "helper.R.read"))
        check_rows(p, expected, body)


def _nested(p):
    # A locked child can live inside the parent's source directory. Its
    # primitive belongs to the child and the forwarding call to the parent.
    code = '''import leaf
import "./leaf/src/helper.qq" as local
value(p *uint) uint uses mem:
 x=local.extra(p)
 x+leaf.read(p)
'''
    outer = p.package("bridge", code, '[deps]\nleaf={path="src/leaf"}\n')
    leaf = outer / "src/leaf"
    (leaf / "src").mkdir(parents=True)
    # Use the lock directory even when there is no manifest at that location.
    (leaf / "src/lib.qq").write_text("read(p *uint) uint uses mem: p[0]\n")
    (leaf / "src/helper.qq").write_text("extra(p *uint) uint uses mem: p[0]\n")
    (p.src / "main.qq").write_text("import bridge\nentry(p *uint) uint uses mem: bridge.value(p)\n")
    base = 'name="client"\n[deps]\nbridge={path="../registry/dist/bridge"}\n'
    p.doc.write_text(base + '[allow-unsafe]\nbridge=["mem"]\nleaf=["mem"]\n')
    p.run("sync")
    p.both()
    sites = [_expect("bridge", "mem", (5, "value")), _expect("leaf", "mem", (1, "read"))]
    sites[0]["required_by"].insert(0, {"function": "helper.extra", "file": "src/leaf/src/helper.qq", "line": 1})
    _report(p, sites, "granted")
    p.doc.write_text(base)
    p.both("[allow-unsafe]", "mem")
    _report(p, sites, "missing grant")


def deferred_routes(p):
    program = packages(p, False)
    helper = p.base / "outer/bridge/leaf/helper.qq"
    helper.write_text(helper.read_text() + "R.now(p *uint) uint uses mem: p[0]\n")
    imports = _RECEIVER_IMPORTS
    header = imports + """main() uint uses mem panic:
 x=9
 p=&x
 _=a.safe(p)+b.safe(p)+c.safe(p)
 """
    cases = []
    for last in ("r=b.R{2}", "defer { r=b.R{2} }"):
        cases.append((header + f"r=a.R{{1}}\n defer {{ assert(r.x==2); _=r.read(p) }}\n {last}\n 0\n", [("b", "read")]))
    for transfer, n in (("break", 2), ("continue", 1)):
        cases.append((header + f"""r=a.R{{1}}
 for i..{n}:
  defer {{ assert(r.x==3); _=r.read(p); r=b.R{{2}} }}
  r=c.R{{3}}
  {transfer}
 assert(r.x==2)
 _=r.now(p)
 0
""", [("b", "now"), ("c", "read")]))
    for tail in ("return r", "r"):
        cases.append((header + f"""f=|| {{ r=a.R{{1}}; defer {{ r=b.R{{2}} }}; {tail} }}
 v=f()
 assert(v.x==1)
 v.read(p)-9
""", [("a", "read")]))
    # The failure path sees the original receiver. Its deferred write must
    # not replace the receiver used by the successful operand.
    for prefix, ty, empty, full in (
        ("step(p *uint) ?uint: if *p==0: none else: 1\n", "?uint", "walk(&x)==none", "walk(&x)!=none"),
        ("type Input=empty|stop\nstep(p *uint) uint!Input:\n if *p==0: fail empty\n 1\n",
         "uint!Input", "(walk(&x) !_: 0)==0", "(walk(&x) !_: 0)==1"),
    ):
        cases.append((imports + prefix + f"""walk(p *uint) {ty} uses mem panic:
 _=a.safe(p)+b.safe(p)+c.safe(p)
 r=a.R{{1}}
 defer {{ _=r.read(p); r=b.R{{2}} }}
 _=step(p)?
 assert(r.x==1)
 _=r.now(p)
 r=c.R{{3}}
 1
main() uint uses mem panic:
 x=0
 assert({empty})
 x=1
 assert({full})
 0
""", [("a", "read"), ("a", "now"), ("c", "read")]))
    mounts = {"a": ("bridge", "leaf/helper.qq"), "b": ("leaf", "helper.qq"), "c": ("outer", "bridge/leaf/helper.qq")}
    for i, (source, sites) in enumerate(cases):
        program.write_text(source)
        if i == 0:
            p.run("sync")
        p.run("check")
        rows = [(mounts[alias][0], "mem", mounts[alias][1], 4 if name == "read" else 9, f"helper.R.{name}")
                for alias, name in sites]
        check_rows(p, rows, source)


def cleanup_edges(p):
    p.package("leaf", """struct Token: p *uint
Token.close() uses mem: _=p[0]
struct Safe: p *uint
Safe.close(): _=*p
struct Port: n uint
Port.close() uses mmio: asm_u32(0xd503201f)
""")
    p.package("calc", """import leaf
struct Wrapper: token leaf.Token, port leaf.Port
struct Here: p *uint
Here.close() uses mem: _=p[0]
consume(
 t leaf.Token
) uint uses mem: *t.p
read(p *uint) uint uses mem mmio:
 local=Here{p}
 safe=leaf.Safe{p}
 if false: _=leaf.Token{p}
 direct=leaf.Token{p}
 wrapped=Wrapper{leaf.Token{p},leaf.Port{2}}
 wrapped.token=leaf.Token{p}
 owned=leaf.Token{p}
 drop_val(&owned)
 _,j=(leaf.Token{p},1)
 manual=leaf.Token{p}
 if true: manual.close()
 use scoped=leaf.Token{p}
 j+*scoped.p+*safe.p+*local.p+*direct.p+*wrapped.token.p+consume(leaf.Token{p})
""", '[deps]\nleaf="1.0.0"\n')
    (p.src / "main.qq").write_text("import calc\nmain() uint uses mem mmio { x=1; calc.read(&x) }\n")
    base = 'name="app"\n[deps]\ncalc="1.0.0"\n[allow-unsafe]\nleaf=["mem","mmio"]\n'
    p.doc.write_text(base + 'calc=["mem","mmio"]\n')
    p.run("sync")
    p.both()
    # Only a boundary crossing charges the caller. Preserve the parameter
    # span and distinguish constructing an owner from dropping it explicitly.
    sites = [
        _expect("calc", "mem", (4, "Here.close"), (6, "consume"), (12, "read"), (13, "read"),
                (14, "read"), (16, "read"), (17, "read"), (19, "read"), (20, "read")),
        _expect("calc", "mmio", (13, "read")),
        _expect("leaf", "mem", (2, "Token.close")),
        _expect("leaf", "mmio", (6, "Port.close")),
    ]
    _report(p, sites, "granted")
    p.doc.write_text(base + 'calc=["mem"]\n')
    p.both("[allow-unsafe]", "calc", "mmio")
    _report(p, sites)


def cleanup_aliases(p):
    program = packages(p, True)
    (program.parent / "leaf/helper.qq").write_text("""struct Token: p *uint
Token.close() uses mem: _=p[0]
safe(p *uint) uint: *p
""")
    imports = 'import "./leaf/helper.qq" as a\nimport leaf/helper as b\n'
    entry = "read(p *uint) uint uses mem:\n _=a.safe(p)+b.safe(p)\n "
    # A replacement closes the old value at the assignment. The final
    # value closes at the binding, possibly under a different import.
    for decl, body, caller, line, local in [
        ("struct Wrap: own b.Token\n", "w=Wrap{b.Token{p}}\n *w.own.p", "read", 6, False),
        ("struct Pair: x a.Token,y b.Token\n", "q=1\n w=Pair{y=b.Token{p} x=a.Token{&q}}\n *w.x.p+*w.y.p",
         "read", 7, True),
        ("eat(v b.Token) uint uses mem: *v.p\n", "eat(b.Token{p})", "eat", 3, False),
        ("eat(t (b.Token,uint)) uint uses mem: t.1\n", "eat((b.Token{p},7))", "eat", 3, False),
        ("make(p *uint) (b.Token,uint): (b.Token{p},7)\n", "_,k=make(p)\n k", "read", 6, False),
        ("", "t=((b.Token{p},3),7)\n t.1", "read", 5, False),
        ("", "q=2\n t=[b.Token{p},a.Token{&q}]\n *t[0].p+*t[1].p", "read", 6, True),
        ("", "t=(b.Token{p},7)\n t=(a.Token{p},8)\n t.1", "read", 6, True),
        ("", "t=a.Token{p}\n t=b.Token{p}\n *t.p", "read", 5, True),
        ("", "t=b.Token{p}\n t=a.Token{p}\n *t.p", "read", 6, True),
        ("", "t=a.Token{p}\n if *p>0 { t=b.Token{p}; return *t.p }\n *t.p", "read", 5, True),
        ("", "t=b.Token{p}\n if false: t=a.Token{p}\n *t.p", "read", 5, False),
        ("", "t=b.Token{p}\n if true: t.close()\n 0", "read", 6, False),
    ]:
        program.write_text(imports + decl + entry + body + "\n")
        p.run("sync")
        p.both()
        sites = [("bridge", "mem", "lib.qq", line, f"bridge.{caller}"),
                 ("leaf", "mem", "helper.qq", 2, "helper.Token.close")]
        if local:
            sites.append(("bridge", "mem", "leaf/helper.qq", 2, "helper.Token.close"))
        check_rows(p, sites, body)

    # An explicit close in a conditional operand must leave the automatic
    # close reachable when the left side short-circuits.
    for rhs, line in [
        ("_=(*p==9)||(if true { drop_val(&t); false } else: false)", 6),
        ("x ?uint=if *p==9: 1 else: none\n x??=if true { drop_val(&t); 2 } else: 3", 7),
    ]:
        body = "t=b.Token{p}\n " + rhs + "\n 0"
        program.write_text(imports + entry + body + "\n")
        p.run("sync")
        p.both()
        check_rows(p, [("bridge", "mem", "lib.qq", 5, "bridge.read"),
                       ("bridge", "mem", "lib.qq", line, "bridge.read"),
                       ("leaf", "mem", "helper.qq", 2, "helper.Token.close")], body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    qq, qqc = args.qq.resolve(), args.qqc.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-audit-routes-") as tmp:
        for through in (False, True):
            verify(Project(Path(tmp) / str(through), qq, qq), through)
        short_circuit(Project(Path(tmp) / "short", qq, qq))
        guarded_routes(Project(Path(tmp) / "guards", qq, qq))
        optional_values(Project(Path(tmp) / "optional", qq, qq))
        diamond(Project(Path(tmp) / "diamond", qq, qq))
        callbacks(Project(Path(tmp) / "callbacks", qq, qq))
        _nested(Project(Path(tmp) / "nested", qq, qqc))
        cleanup_edges(Project(Path(tmp) / "cleanup", qq, qqc))
        cleanup_aliases(Project(Path(tmp) / "shared", qq, qqc))
        deferred_routes(Project(Path(tmp) / "deferred", qq, qqc))
    print("PASS shared module package routes")


if __name__ == "__main__":
    main()
