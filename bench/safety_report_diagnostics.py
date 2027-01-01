"""Check reported call, mutation and borrow locations."""

from diag_ownership_help import COPY
from query_session import same, session

ARENA_VIEW = """struct Pool: buf *byte, used uint
Pool.take() []byte uses alloc: trust arena { buf[0..1] }
Pool.reset(): used=0
f(p *Pool) uint uses alloc:
 s=p.take()
 p.reset()
 p.reset()
 s.len
"""
PARAM_VIEW = """import std/vec
struct Row: n uint
struct Table: rows vec.Vec<Row>
struct Holder: p *Table
get(t *Table,i uint) *Row uses alloc panic:
 defer:
  use v=vec.new<Holder>()
  v.push(Holder{t})
  v[0].p.rows.reserve(32)
  v[0].p.rows.reserve(64)
 &t.rows[i]
"""

def check_diagnostic_sites(qq, seed, cwd, main, run, report):
    # A temporary stays in the overlap after the loop. Only t is still in scope.
    for call in ("pair(a,t)", "pair(t=t,a=a)"):
        main.write_text("""import std/vec
struct Span: start,len uint
struct Role: refs str,parent Span
struct Table: roles vec.Vec<Role>
struct Audit: errors vec.Vec<str>
add(a *Audit,p const *vec.Vec<str>) uses alloc: a.errors.push(p[0])
pair(a *Audit,t *Table): _=a.errors.len
audit(t *Table,a *Audit) uses alloc:
 for i..2:
  rid=t.roles[i].refs
  pending=vec.new<str>()
  pending.push(rid)
  add(a,&pending)
 """ + call + "\n")
        for exe in filter(None, (qq, seed)):
            errors = run("check", "--json", exe=exe, code=1)["errors"]
            alias, = (row for row in errors if row["code"] == "E132" and row["line"] == 14)
            if "cannot borrow 't' as mutable" not in alias["msg"]:
                raise AssertionError(alias)
    # Both the destination and the stored string source reach the loop variable.
    main.write_text("""import std/vec
struct List: items vec.Vec<str>
add(out *List, names *vec.Vec<str>, label str) uses alloc:
 out.items.push(names.get(0))
 out.items.push(label)
run(out *List, names *vec.Vec<str>) uses alloc:
 add(out,names,"item")
 for s in out.items.as_const_slice(): out.items.push(s)
""")
    for exe in filter(None, (qq, seed)):
        alias, = (row for row in run("check", "--json", exe=exe, code=1)["errors"] if row["code"] == "E132")
        if alias["line"] != 8 or "cannot borrow 'out' as mutable" not in alias["msg"]:
            raise AssertionError(alias)
    # Follow private calls through a cycle and a locally supplied callback.
    # A trusted call, a user field and a forwarded callback must not explain
    # the unrelated cast in a generic function.
    main.write_text("""import std/str
import std/vec
struct Row: len uint
append(b *str.Buf):
 trust { _shrink(b) }
 _visit(b,2)
_visit(b *str.Buf,n uint):
 if n>0: _nested(b,n-1)
_nested(b *str.Buf,n uint):
 if n>0: _visit(b,n-1)
 trust { b.len=0 }
 b.len+=n
_shrink(b *str.Buf): b.len--
reset(v *vec.Vec<uint>):
 with v
 len=0
_run<F>(f F): _=f()
_work() uint { use v=str.buf_from("x"); _shrink(&v); 0 }
local() uses alloc: _run(move || { _work() })
unrelated<F>(r *Row,b *str.Buf,f F):
 trust { _visit(b,2) }
 r.len++
 _=0 as *uint
 _run(f)
forward(r *Row,b *str.Buf) uses alloc mem: unrelated(r,b,move || { _work() })
""")
    for exe in filter(None, (qq, seed)):
        errors = run("check", "--json", exe=exe, code=1)["errors"]
        if not (all(e["code"] == "E105" and "fix" not in e for e in errors)):
            raise AssertionError(errors)
        grow, reset, shrink, other = errors
        if not (grow["mutation"] == {"file": "main.qq", "line": 12, "col": 2}):
            raise AssertionError(grow)
        if not (".push()" in grow["msg"] and ".truncate()" not in grow["msg"]):
            raise AssertionError(grow)
        if not (reset["mutation"] == {"file": "main.qq", "line": 16, "col": 2} and ".clear()" in reset["msg"]):
            raise AssertionError(reset)
        if not (shrink["mutation"] == {"file": "main.qq", "line": 13, "col": 22} and ".truncate()" in shrink["msg"]):
            raise AssertionError(shrink)
        if not ("mutation" not in other and other["msg"].endswith(": mem")):
            raise AssertionError(other)
        if not (other["origin"] == {"file": "main.qq", "line": 23, "col": 4, "reason": "unsafe cast requires mem", "chain": ["unrelated"]}):
            raise AssertionError(other)
        _, notes = run("check", exe=exe, code=1)
        if not (notes.count(b"note:") == 4 and b"main.qq:12:2: note: protected length access" in notes):
            raise AssertionError(notes)
        if not (b"main.qq:23:4: note: unsafe cast requires mem" in notes):
            raise AssertionError(notes)
    # E105 causal provenance (chain and leaf trigger) and best-effort cost/ownership.
    main.write_text('import std/json\n_advance(s str) uint:\n p=json.parser(s)\n p.pos=1\n p.pos\nmain() int:\n n=_advance("{}")\n if n==1: 0 else: 1\n')
    for exe in filter(None, (qq, seed)):
        err, = run("check", "--json", exe=exe, code=1)["errors"]
        if not (err["code"] == "E105" and err["line"] == 6):
            raise AssertionError(err)
        if not (err["origin"] == {
            "file": "main.qq", "line": 4, "col": 2,
            "reason": "writing field 'pos' of protected std struct 'json.Parser' requires mem. "
                      "Use a public method on the struct when it provides the needed operation",
            "chain": ["main", "_advance"],
        }):
            raise AssertionError(err)
        _, notes = run("check", exe=exe, code=1)
        if not (
            b"main.qq:4:2: note: writing field 'pos' of protected std struct 'json.Parser' requires mem. "
            b"Use a public method on the struct when it provides the needed operation (via main -> _advance)"
            in notes
        ):
            raise AssertionError(notes)
        compact, cerr = run("check", "--compact", exe=exe, code=1)
        if not (not cerr and b"main.qq:6:1 E105 function 'main' performs undeclared effect(s): mem (origin at 4:2)" in compact):
            raise AssertionError((compact, cerr))
    cost_e105 = run("cost", "--json", code=1)
    if not (not cost_e105["ok"] and cost_e105["errors"][0]["code"] == "E105"):
        raise AssertionError(cost_e105)
    cost_fns = {f["name"]: f for f in cost_e105["functions"]}
    if not ("mem" in cost_fns["main._advance"]["inferred_effects"] and "mem" in cost_fns["main.main"]["inferred_effects"]):
        raise AssertionError(cost_fns)
    own_e105 = run("ownership", "main", "--full", "--json", code=0)
    if not (own_e105["ok"] and own_e105["effect_errors"] == 1 and "mem" in own_e105["inferred_effects"]):
        raise AssertionError(own_e105)
    with session(qq, cwd, main.name) as query:
        if not (same(query, "c", "cost", "cost --fn _advance", "ownership main --full") == own_e105):
            raise AssertionError()
    # Nested std struct field method call points directly to the offending receiver method.
    main.write_text('import std/http\nmain() uses io alloc net:\n srv=http.serve_listen("127.0.0.1",0) !_: return\n _=srv.ln.set_nonblock(true) !_: return\n srv.close()\n')
    for exe in filter(None, (qq, seed)):
        err, = run("check", "--json", exe=exe, code=1)["errors"]
        if not (err["code"] == "E105" and err["origin"] == {
            "file": "main.qq", "line": 4, "col": 4,
            "reason": "calling 'set_nonblock' on field 'ln' of protected std struct 'http.Server' requires mem. "
                      "Use a public method on the struct when it provides the needed operation",
            "chain": ["main"],
        }):
            raise AssertionError(err)
    # Follow aliases to the local whose storage escapes. A join has no unique declaration.
    d = report("""alias() str uses alloc:
 b=str.buf_from("hi")
 s=b.as_str()
 t=s
 t
choose(flag bool) str uses alloc:
 a=str.buf_from("x")
 b=str.buf_from("y")
 s=if flag: a.as_str() else: b.as_str()
 s
""", 1)
    for exe in filter(None, (qq, seed)):
        first, other = run("check", "--json", exe=exe, code=1)["errors"]
        if not (first["code"] == other["code"] == "E122" and "return str.Buf" in first["msg"]):
            raise AssertionError(first)
        if not (first["origin"] == d["errors"][0]["origin"] == {
            "file": "main.qq", "line": 2, "col": 2, "reason": "local 'b' declared here", "chain": []}):
            raise AssertionError(first)
        if not ("origin" not in other):
            raise AssertionError(other)
        _, notes = run("check", exe=exe, code=1)
        if not (notes.count(b"note:") == 1 and b"main.qq:2:2: note: local 'b' declared here" in notes):
            raise AssertionError(notes)
        compact, _ = run("check", "--compact", exe=exe, code=1)
        if not (compact.count(b"(origin at ") == 1 and b"(origin at 2:2)" in compact):
            raise AssertionError(compact)
    # The vector retains strings from a second parameter. Only the vector itself is resized.
    main.write_text("""import std/vec
struct List: items vec.Vec<str>
merge(dst *List, other *vec.Vec<str>) uses alloc:
 dst.items.push(other.get(0))
run(dst *List, other *vec.Vec<str>) uses alloc:
 merge(dst,other)
 for _ in dst.items.as_const_slice(): dst.items.reserve(2)
""")
    for exe in filter(None, (qq, seed)):
        err, = run("check", "--json", exe=exe, code=1)["errors"]
        if (err["code"], err["msg"], err["origin"]["line"]) != (
            "E130", "cannot mutate 'dst' while iterating over it", 7
        ):
            raise AssertionError(err)
    # Follow a stored alias to its local, but do not pick a branch at a join.
    d = report("""store(out **uint,flag bool):
 x=1
 y=2
 link=&x
 *out=link
 *out=if flag: &x else: &y
""", 1)
    for exe in filter(None, (qq, seed)):
        first, other = run("check", "--json", exe=exe, code=1)["errors"]
        if not (first["code"] == other["code"] == "E122" and first["line"] == 5):
            raise AssertionError(first)
        if not (first["origin"] == d["errors"][0]["origin"] == {
            "file": "main.qq", "line": 2, "col": 2, "reason": "local 'x' declared here", "chain": []}):
            raise AssertionError(first)
        if not ("origin" not in other):
            raise AssertionError(other)
    # A loop-body local is introduced below the loop caret. An index has no second site.
    main.write_text("""body() uint:
 p ?*uint=none
 for i..3:
  y=i+1
  p=&y
  break
 if p as q: return *q
 0
index() uint:
 p ?const *uint=none
 for i..3: p=&i
 if p as q: return *q
 0
copy() uint:
 p ?uint=none
 for i..3: p=i
 p else return 0
""")
    for exe in filter(None, (qq, seed)):
        local, index = run("check", "--json", exe=exe, code=1)["errors"]
        if not ([(d["code"], d["line"], d["col"]) for d in (local, index)] == [
            ("E122", 3, 2), ("E122", 11, 2)]):
            raise AssertionError((local, index))
        for row, name in ((local, "y"), (index, "i")):
            if not (row["msg"] == (
                f"reference to loop-scoped variable '{name}' cannot escape loop "
                "(copy the value or keep the reference inside the loop)"
            )):
                raise AssertionError(row)
        if not (local["origin"] == {
            "file": "main.qq", "line": 4, "col": 3, "reason": "local 'y' declared here", "chain": []}):
            raise AssertionError(local)
        if not ("origin" not in index):
            raise AssertionError(index)
    # Named arguments still use source order when a call can store through a parameter and in a global.
    d = report("""iface Sink: put(p *uint) uses state
save(s Sink,p *uint) uses state: s.put(p)
bad(s Sink) uses state:
 x=1
 save(p=&x,s=s)
""", 1)
    for exe in filter(None, (qq, seed)):
        err, = run("check", "--json", exe=exe, code=1)["errors"]
        if not (err["code"] == "E122" and "in a global" in err["msg"]):
            raise AssertionError(err)
        if not (err["origin"] == d["errors"][0]["origin"] == {
            "file": "main.qq", "line": 5, "col": 9, "reason": "argument 1 borrows local data", "chain": []}):
            raise AssertionError(err)
    d = report('f() uses alloc:\n use b=str.buf_new()\n s=b.as_str()\n b.push("abc")\n _=s.len\n', 1)
    if not (d["ownership_errors"] == 1 and d["errors"][0]["code"] == "E130"):
        raise AssertionError(d)
    if not (d["errors"][0]["mutation"] == {"file": "main.qq", "line": 4, "col": 2}):
        raise AssertionError()
    if seed:
        seed_err, = run("check", "--json", exe=seed, code=1)["errors"]
        if not (seed_err["code"] == "E130" and seed_err["mutation"] == d["errors"][0]["mutation"]):
            raise AssertionError()
    main.write_text("f() uses alloc:\n use v=vec.new<uint>()\n v.push(1)\n p=v.at(0) else return\n v.push(2)\n v.push(3)\n _=*p\n")
    err, = run("c", "--json", code=1)["errors"]
    if not ((err["code"], err["line"], err["col"]) == ("E130", 7, 5)):
        raise AssertionError(err)
    if not (err["mutation"] == {"file": "main.qq", "line": 5, "col": 2}):
        raise AssertionError(err)
    # Reading a scalar before the mutation saves the value. A string still borrows.
    source = """struct Row: tag uint, label str
struct Job: row Row, count uint
peek(j const *Job) const *Row: &j.row
touch(k *uint, x uint): *k=x
run(job Job) uint:
 ctx=peek(&job)
 touch(&job.count,ctx.tag)
 touch(&job.count,ctx.tag)
 ctx.label.len
"""
    main.write_text(source)
    hint = "save 'ctx.tag' before the change"
    for exe in filter(None, (qq, seed)):
        tag, label = run("check", "--json", exe=exe, code=1)["errors"]
        if not (tag["code"] == label["code"] == "E130" and hint in tag["msg"] and "old value" not in label["msg"]):
            raise AssertionError((tag, label))
        _, text = run("check", exe=exe, code=1)
        if text.count(hint.encode()) != 1:
            raise AssertionError(text)
    repaired = source.replace("ctx.tag", "tag").replace("ctx.label.len", "size")
    main.write_text(repaired.replace("ctx=peek(&job)", "ctx=peek(&job)\n tag=ctx.tag\n size=ctx.label.len"))
    for exe in filter(None, (qq, seed)):
        run("check", "--json", exe=exe)
    # A container holding a stale view needs a new view, even for a length read.
    main.write_text("""import std/str
import std/vec
run() uint uses alloc:
 line=str.buf_new()
 toks=vec.new<str>()
 toks.push(line.as_str())
 line.clear()
 toks.len
""")
    for exe in filter(None, (qq, seed)):
        stale, = run("check", "--json", exe=exe, code=1)["errors"]
        if stale["code"] != "E130" or "save 'toks.len'" in stale["msg"]:
            raise AssertionError(stale)
    d = report("f(flag bool):\n x=1\n y=2\n p=if flag: &x else: &y\n if flag:\n  x=3\n else:\n  y=4\n x=5\n _=*p\n", 1)
    if not (d["errors"][0]["msg"] == "use of 'p' invalidated by mutation of 'x'"):
        raise AssertionError(d)
    if not (d["errors"][0]["mutation"] == {"file": "main.qq", "line": 6, "col": 3}):
        raise AssertionError(d)
    if not (d["errors"][0]["binding"] == {"file": "main.qq", "line": 4, "col": 2}):
        raise AssertionError()
    # A typed shadow declares a different local. A reassignment keeps the first declaration.
    for ty, line in ((" *uint", 5), ("", 4)):
        main.write_text(f"f():\n x=1\n y=2\n p=&x\n p{ty}=&y\n y=3\n _=*p\n")
        for exe in filter(None, (qq, seed)):
            err, = run("check", "--json", exe=exe, code=1)["errors"]
            if not (err["code"] == "E130" and err["line"] == 7):
                raise AssertionError(err)
            if not (err["binding"] == {"file": "main.qq", "line": line, "col": 2}):
                raise AssertionError(err)
            if not (err["mutation"] == {"file": "main.qq", "line": 6, "col": 2}):
                raise AssertionError(err)
    # A deferred close can invalidate a returned local. A condition introduces
    # its view in the loop header. Neither location is the final read.
    for src, line in (
        ("import std/vec\nbad(v *vec.Vec<uint>) []uint uses alloc:\n s=v.as_slice()\n defer: v.close()\n return s\n", 3),
        ("check(b bytes) uint uses alloc:\n if b.len==0: return 0\n opt ?str=b as str\n"
         " while opt as t:\n  b[0]='X'\n  return t.len\n 0\n", 4),
    ):
        main.write_text(src)
        for exe in filter(None, (qq, seed)):
            err, = run("check", "--json", exe=exe, code=1)["errors"]
            if not (err["code"] == "E130" and err["binding"] == {"file": "main.qq", "line": line, "col": 2}):
                raise AssertionError(err)
    # An implicit branch cleanup has a declaration but no explicit write site.
    main.write_text("choose(flag bool) uint uses alloc:\n s=if flag:\n  buf=str.repeat(\"x\",1)\n"
                    "  buf.as_str()\n else: \"empty\"\n s.len\n")
    for exe in filter(None, (qq, seed)):
        err, = run("check", "--json", exe=exe, code=1)["errors"]
        if not ((err["code"], err["line"], err["col"]) == ("E130", 4, 3)):
            raise AssertionError(err)
        if not (err["msg"] == ("scope cleanup closes 'buf' before this view can be used "
                              "(keep the owner alive or make an owned copy)")):
            raise AssertionError(err)
        if not ("mutation" not in err and err["origin"] == {
            "file": "main.qq", "line": 3, "col": 3, "reason": "owner declared here", "chain": []}):
            raise AssertionError(err)
        _, notes = run("check", exe=exe, code=1)
        if not (b"main.qq:3:3: note: owner declared here" in notes):
            raise AssertionError(notes)
    # The holder borrows only after its declaration. Neither declaration
    # is a write or the start of the borrow.
    head = "struct Holder: data str\nHolder.close(): _=data.len\nrun():\n"
    holder, owner = ' holder=Holder{""}\n', ' source=Holder{""}\n'
    retain = " holder.data=source.data\n"
    for exe in filter(None, (qq, seed)):
        main.write_text(head + holder + owner + retain)
        err, = run("check", "--json", exe=exe, code=1)["errors"]
        hint = "declare 'source' before 'holder'"
        if err["code"] != "E130" or hint not in err["msg"] or "mutation" in err:
            raise AssertionError(err)
        if [(e["kind"], e["line"], e["col"]) for e in err["timeline"]] != [
            ("owner_created", 5, 2), ("conflict_op", 4, 2)
        ]:
            raise AssertionError(err)
        _, notes = run("check", exe=exe, code=1)
        if hint.encode() not in notes or b"main.qq:5:2: note: owner declared here" not in notes:
            raise AssertionError(notes)
        # A defer changes name lookup without introducing a new block for its neighbors.
        main.write_text("noop(): _=0\n" + head + holder + " defer noop()\n" + owner + retain)
        err, = run("check", "--json", exe=exe, code=1)["errors"]
        if hint not in err["msg"] or err["origin"]["line"] != 7:
            raise AssertionError(err)
        main.write_text(head + owner + holder + retain)
        run("check", exe=exe)
        main.write_text(head + holder + owner + retain + ' source=Holder{"next"}\n')
        err, = run("check", "--json", exe=exe, code=1)["errors"]
        if err["code"] != "E130" or "origin" in err or hint in err["msg"] or err["mutation"]["line"] != 7:
            raise AssertionError(err)
        main.write_text(head.replace("run()", "run(flag bool)") + holder + " if flag:\n " + owner + " " + retain)
        err, = run("check", "--json", exe=exe, code=1)["errors"]
        if err["code"] != "E130" or hint in err["msg"]:
            raise AssertionError(err)
    # Repeated writes keep the first site. Building the deferred container is still valid.
    for src, line, col in ((ARENA_VIEW, 6, 2), (PARAM_VIEW, 9, 3)):
        err, = report(src, 1)["errors"]
        expected = {"file": "main.qq", "line": line, "col": col}
        if not (err["code"] == "E130" and err["mutation"] == expected):
            raise AssertionError(err)
        if src == PARAM_VIEW:
            if not ("binding" not in err):
                raise AssertionError(err)
        if seed:
            seed_err, = run("check", "--json", exe=seed, code=1)["errors"]
            if not (seed_err["code"] == "E130" and seed_err["mutation"] == expected):
                raise AssertionError(seed_err)
    err, = report("bad(raw str.Buf) str uses alloc: raw.as_str()\n", 1)["errors"]
    if not (err["code"] == "E122" and "mutation" not in err and "binding" not in err):
        raise AssertionError(err)
    # A moved buffer's view follows its new owner. Implicit cleanup has no write location.
    main.write_text('f() uses alloc:\n x=str.buf_new()\n y=str.buf_new()\n text=x.as_str()\n'
                    ' y=x\n x=str.buf_new()\n y.push("next")\n _=text.len\n' + main.read_text())
    for exe in filter(None, (qq, seed)):
        for flags in ((), ("--fix", "--dry-run")):
            out, notes = run("check", *flags, exe=exe, code=1)
            if not (not out and notes.count(b"error[E130]") == 1 and notes.count(b"error[E122]") == 1):
                raise AssertionError((out, notes))
            if not (notes.count(b"note:") == 2 and b"main.qq:7:2: note: borrow invalidated here" in notes):
                raise AssertionError(notes)
            if not (b"main.qq:4:2: note: view declared here" in notes):
                raise AssertionError()
        compact, stderr = run("check", "--compact", exe=exe, code=1)
        if not (not stderr and compact.count(b"(mutation at ") == 1):
            raise AssertionError(compact)
        expected = (f"8:4 E130 use of 'text' invalidated by mutation of 'y' (help: {COPY}) "
                    "(mutation at 7:2) (binding at 4:2)").encode()
        if expected not in compact:
            raise AssertionError(compact)
