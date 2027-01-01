#!/usr/bin/env python3
"""Check ownership timelines in ordinary and cutover diagnostics."""

import argparse
import json
from pathlib import Path
import tempfile

from cases import build_cases
from diag_loop_borrows import later_iteration
from diag_replacements import replacement_calls
from test_diag_display_columns import text_headers
from test_diag_timeline import BORROW, CLEANUP, CONFLICT, CUTOVER, END, MOVE, NAME, OWNER, ROOT, events, require, run


SOURCE = """import std/vec
import std/iter
cursor() uses alloc:
 v=vec.new<uint>()
 it=v.iter_ref()
 use moved=v
 _=it.next()
"""


def inline_writes():
    def setups():
        for ty, init, target, result, read in (
            ("Box", "Box{Pair{base, base}}", "{}.pair.first", "box.pair", "box.pair.first"),
            ("[2]str", "[base, base]", "(*{})[0]", "Pair{box[0], box[1]}", "box[0]"),
        ):
            pointer = "(&box)"
            indexed = target.format(f"{pointer}[0 as uint]") if ty == "Box" else f"i = 0 as uint\n {pointer}[i][0]"
            for update in (target.format(pointer), target.format(f"({pointer} as *{ty})"), indexed):
                mem = update == indexed
                effect = " uses mem" if mem else ""
                helper = f"""rewrite(base, value str) Pair{effect}:
 box = {init}
 {update} = value
 {result}
"""
                call = ' pair = rewrite("red", replacement.as_str())\n text = pair.first'
                scalar = f"""rewrite(base, value str) str{effect}:
 box = {init}
 {update} = value
 {read}
"""
                direct = ' text = rewrite("red", replacement.as_str())'
                local = f""" base = "red"
 box = {init}
 {update} = replacement.as_str()
 text = {read}"""
                yield helper, call, mem, False, False
                yield scalar, direct, mem, False, False
                yield "", local, mem, False, update != indexed or ty != "Box"
        for ty, init, target, read in (
            ("*Pair", "&base_pair", "(*{}).first", "base_pair.first"),
            ("[]str", "items[..]", "(*{})[0]", "items[0]"),
        ):
            for address in ("(&place)", f"((&place) as *{ty})"):
                backing = 'base_pair = Pair{"a", "b"}' if ty == "*Pair" else 'items = ["a", "b"]'
                yield "", f""" {backing}
 place = {init}
 {target.format(address)} = replacement.as_str()
 text = {read}""", False, False, ty == "*Pair"

    def indexed_vectors():
        for target in ("&rows", "(&rows as *Vec<str>)"):
            helper = f"""select_text(part str) str uses alloc:
 use rows = vec.new<str>()
 rows.push("")
 ({target})[0] = part
 rows[0]
"""
            yield helper, " text = select_text(replacement.as_str())", False, False, False
        for decl, init, target, read, cleanup in (
            ("", "vec.new<str>()", "(*alias)", "batch", False),
            ("struct Batch: rows Vec<str>\n", "Batch{vec.new<str>()}", "alias.rows", "batch.rows", True),
        ):
            setup = f""" use batch = {init}
 {read}.push("")
 alias = &batch
 (&{target})[0] = replacement.as_str()
 text = {read}[0]"""
            yield decl, setup, False, cleanup, True

    for extra, cases in (("", setups()), ("import std/vec\n", indexed_vectors())):
        for method, setup, mem, cleanup, traced in cases:
            for owner in ("replacement", "independent"):
                source = f"""import std/str
{extra}struct Pair: first, second str
struct Box: pair Pair
{method}main() uint uses alloc{' mem' if mem else ''}:
 use replacement = str.buf_from("blue")
 use independent = str.buf_from("green")
{setup}
 {owner}.push("!")
 text.len
"""
                yield source, owner == "replacement", cleanup, traced


def inline_write_sites(binary, wd):
    for source, affected, cleanup, traced in inline_writes():
        (wd / NAME).write_text(source, encoding="utf-8")
        for flags in ((), ("--safety-cfg-shadow",)):
            result = run(binary, wd, NAME, "--json", *flags, status=int(affected))
            rows = json.loads(result.stdout).get("errors", [])
            if affected:
                require(len(rows) == 1 + int(cleanup), rows)
                row = rows[0]
                require(row["code"] == "E130", row)
                last = source.count("\n")
                start = [(BORROW, last - 2, 2)]
                if traced:
                    # The view was stored before it was read into text.
                    lines = source.splitlines()
                    owner = lines.index(' use replacement = str.buf_from("blue")') + 1
                    col = lines[-4].index("replacement.as_str()") + 1
                    start = [(OWNER, owner, 2), (BORROW, last - 3, col)]
                timeline = events(*start, (END, last - 1, 2), (CONFLICT, last, 2))
                require(row["timeline"] == timeline, row)
                if cleanup:
                    # The enclosing record also reads its vector during cleanup.
                    close = events((END, last - 1, 2), (CONFLICT, last - 6, 2))
                    require(rows[1]["code"] == "E130" and rows[1]["timeline"] == close, rows[1])
            else:
                require(not rows, rows)


def indexed_summary(binary, wd):
    for element, write in (("Entry[2]", "p.slots[i].n"), ("Entry[2]", "p.slots[..][i].n"),
                           ("Entry[2]", "(p as *Rows).slots[i].n"), ("Entry[2]", "(&(*p)).slots[i].n"),
                           ("Entry[2]", "p.data[i].n"), ("[]Entry", "p.data[i].n")):
        same = ".data" in write
        (wd / NAME).write_text(f"""struct Entry: n uint
struct Rows: data,slots {element}
touch(i uint,p *Rows): {write}=7
f(p *Rows) uint:
 v=p.data[..]
 touch(0,p)
 v[0].n
""")
        result = run(binary, wd, NAME, CUTOVER, "--json", status=int(same))
        if same:
            row, = json.loads(result.stdout)["errors"]
            require(row["code"] == "E130" and row["mutation"]["line"] == 6, row)

    # The short field mask covers only the first parameter's first 63 fields.
    # Both paths must preserve the actual first write to the borrowed array.
    for arg, call, padding in (("i uint,p *Bag", "0,p", 0), ("p *Bag,i uint", "p,0", 62)):
        pad = "".join(f"b{i} bool\n " for i in range(padding))
        for field, later in (("slots", False), ("slots", True), ("data", True)):
            src = f"""struct Bag:
 data uint[2]
 {pad}slots uint[2]
touch({arg}): p.{field}[i]=7
f(p *Bag) uint:
 v=p.data[..]
 touch({call})
"""
            if later:
                src += " p.data[0]=9\n"
            (wd / NAME).write_text(src + " v[0]\n")
            result = run(binary, wd, NAME, CUTOVER, "--json", status=int(later))
            rows = json.loads(result.stdout).get("errors", [])
            if later:
                row, = rows
                line = (7 if field == "data" else 8) + padding
                want = events((OWNER, 5 + padding, 3), (BORROW, 6 + padding, 4),
                              (END, line, 2), (CONFLICT, 9 + padding, 2))
                require(row["code"] == "E130" and row["timeline"] == want, row)
            else:
                require(not rows, rows)


def borrowed_cleanup(binary, wd):
    from diag_receiver_args import receiver_args

    receiver_args(binary, wd)
    indexed_summary(binary, wd)
    inline_write_sites(binary, wd)
    # Only the second field is closed. A set of live owners has no field order.
    for fields, statement, line, col, owner in (
        ("&l,&r", "x=R{%s}\n x.close()", 9, 2, "r"),
        ("&r,&l", "_=R{%s}", 8, 4, "l"),
        ("&l,&l", "x=R{%s}\n _=x.a.n", 8, 2, "l"),
    ):
        (wd / NAME).write_text(f"""struct H: n uint
H.close(): _=n
struct R: a,b *H
R.close(): b.close()
probe():
 l=H{{1}}
 r=H{{2}}
 {statement % fields}
main(): probe()
""", encoding="utf-8")
        for flags in ((), (CUTOVER,)):
            rows = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
            row, = [r for r in rows if r["code"] == "E123"]
            who = f"borrowed owner '{owner}'" if flags or fields == "&l,&l" else "a borrowed owner"
            require(row["code"] == "E123" and row["msg"].startswith(f"cleanup may also close {who} ("), binary, row)
            require(row["timeline"] == events((OWNER, 6 if owner == "l" else 7, 2), (CONFLICT, line, col)), binary, row)
            require(row["msg"].encode() in run(binary, wd, NAME, *flags).stderr, binary, row)


def cleanup_hold(binary, wd):
    holder = "struct Holder: data str\nHolder.close(): _=data.len\n"
    source = holder + 'run() uses alloc:\n b=str.buf_from("hi")\n'
    note = "if cleanup can run before the change, move this binding and its uses into a helper"
    for binding, tail, implicit in (
        ("h", "", True),
        ("use h", "", False),
        ("h", " defer h.close()\n", False),
    ):
        path = wd / NAME
        path.write_text(source + " " + binding + '=Holder{b.as_str()}\n' + tail + ' b.push("!")\n', encoding="utf-8")
        row, = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
        require(row["code"] == "E130" and (note in row["msg"]) == implicit, row)
        require(row["msg"].encode() in run(binary, wd, NAME).stderr and "suggest" not in row, row)
        if implicit:
            require(row["timeline"] == events((END, 6, 2), (CONFLICT, 5, 2)), row)
    path.write_text(holder + """size(b const *str.Buf) uint:
 h=Holder{b.as_str()}
 h.data.len
run() uses alloc:
 b=str.buf_from("hi")
 n=size(&b)
 b.push("!")
 _=n
""", encoding="utf-8")
    run(binary, wd, NAME, status=0)


def continue_site(binary, wd):
    # Two continue paths and fallthrough all invalidate the same view.
    (wd / NAME).write_text("""import std/vec
f() uint uses alloc:
 use v=vec.new<uint>()
 s=v.as_slice()
 for i..3:
  if i==0:
   v.push(i)
   continue
  if i==1:
   v.push(i)
   continue
  v.push(2)
 s.len
""", encoding="utf-8")
    row, = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    require(row["code"] == "E130" and row["mutation"] == dict(file=NAME, line=7, col=4), row)
    require(row["timeline"] == events((BORROW, 4, 2), (END, 7, 4), (CONFLICT, 13, 2)), row)


def check(binary, wd):
    cleanup_hold(binary, wd)
    continue_site(binary, wd)
    borrowed_cleanup(binary, wd)
    (wd / NAME).write_text(SOURCE, encoding="utf-8")
    expected = events((OWNER, 4, 2), (BORROW, 5, 5), (MOVE, 6, 12), (CONFLICT, 7, 4))
    for flags, col in (((), 12), ((CUTOVER,), 2)):
        (row,) = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
        if not ((row["code"], row["line"], row["col"]) == ("E130", 7, 4)):
            raise AssertionError(row)
        if not (row["mutation"] == dict(file=NAME, line=6, col=col)):
            raise AssertionError(row)
        if not (row["timeline"] == expected):
            raise AssertionError(("borrow timeline", binary, flags, row))
        if not ("suggest" not in row):
            raise AssertionError(row)
        text = run(binary, wd, NAME, *flags).stderr
        if not (b"owner created at 4:2 -> borrow starts at 5:5 -> owner moved at 6:12" in text):
            raise AssertionError(text)
    replacement_repairs(binary, wd)


def replacement_repairs(binary, wd):
    replacement_calls(binary, wd)
    path = wd / NAME
    owner = "struct Item: n uint\nItem.close(): n=0\nstruct Holder: item Item\n"
    for flags in ((), (CUTOVER,)):
        for before, reason in (("defer p.close()", "cleanup is deferred"), ("if c: p.close()", "every path")):
            path.write_text(owner + f"put(p *Item, c bool):\n {before}\n next=Item{{2}}\n *p=next\n")
            rows = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            require(any(r["code"] == "E123" and reason in r["msg"] for r in rows), rows)
            require(all("mem.replace" not in r["msg"] for r in rows), rows)


def deferred_invalidation(binary, wd, sources):
    expected = events((BORROW, 9, 2), (END, 11, 4), (CONFLICT, 10, 12), (CLEANUP, 10, 2))
    chain = (
        b"  timeline: borrow starts at 9:2 -> borrow ends at 11:4"
        b" -> conflict at 10:12 -> deferred cleanup at 10:2"
    )
    for name, code in sources:
        (wd / NAME).write_text(code, encoding="utf-8")
        for flags in ((), (CUTOVER,)):
            (row,) = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
            if not ((row["code"], row["line"], row["col"]) == ("E130", 10, 12)):
                raise AssertionError(row)
            if not (row["binding"] == dict(file=NAME, line=9, col=2)):
                raise AssertionError(row)
            if not (row["mutation"] == dict(file=NAME, line=11, col=4)):
                raise AssertionError(row)
            if not (row["timeline"] == expected):
                raise AssertionError((name, binary, flags, row))
            if not ("suggest" not in row):
                raise AssertionError(row)
            text = run(binary, wd, NAME, *flags).stderr
            require(text.splitlines().count(chain) == 1, (name, binary, flags, text))


def escape_sites(binary, wd):
    source = """point() *uint:
 item=1
 &item
escape() Fn(uint) uint:
 n=42
 |x| n+x
echo(s const []byte) const []byte: s
keep() uint uses alloc:
 s=echo(str.buf_from("abc")[1..])
 s.len
"""
    (wd / NAME).write_text(source, encoding="utf-8")
    rows = json.loads(run(binary, wd, NAME, CUTOVER, "--json").stdout)["errors"]
    primary = [(r["code"], r["line"], r["col"]) for r in rows]
    require(primary == [("E122", 1, 1), ("E122", 6, 2), ("E122", 9, 4)], rows)
    for row, start, end in zip(rows, [(3, 2), (6, 2), (9, 9)], [(1, 1), (6, 2), (9, 2)]):
        require(row["binding"] == dict(file=NAME, line=start[0], col=start[1]), row)
        require(row["mutation"] == dict(file=NAME, line=end[0], col=end[1]), row)
    headers = text_headers(run(binary, wd, NAME, CUTOVER), NAME)
    errors = [(r["line"], r["col"], b"error[E122]: " + r["msg"].encode()) for r in rows]
    require(headers == [
        errors[0], (3, 2, b"note: borrow starts here"),
        errors[1],
        errors[2], (9, 2, b"note: borrow invalidated here"), (9, 9, b"note: borrow starts here"),
    ], headers)


def repeated_borrow_sites(binary, wd, cases):
    for name, flags, at, start, end, note in (
        ("iteration_direct_for_u64map_mutate", (), (4, 2), (4, 2), (5, 3), b"note: borrow invalidated here"),
        ("m3b_field_self_borrow", (CUTOVER,), (6, 2), (6, 28), (6, 2), b"note: borrow starts here"),
    ):
        (wd / NAME).write_text(cases[name], encoding="utf-8")
        (row,) = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        require((row["code"], row["line"], row["col"]) == ("E130", *at), row)
        require(row["binding"] == dict(file=NAME, line=start[0], col=start[1]), row)
        require(row["mutation"] == dict(file=NAME, line=end[0], col=end[1]), row)
        headers = text_headers(run(binary, wd, NAME, *flags), NAME)
        error = (*at, b"error[E130]: " + row["msg"].encode())
        other = end if at == start else start
        require(headers == [error, (*other, note)], headers)


def non_borrow_headers(binary, wd, cases):
    # A transfer and a capture can point to the same expression.
    for name, expected in (
        ("owned_fn_channel_view_element", [("E134", 3, 5), ("E134", 4, 4), ("E122", 4, 4)]),
        ("receiver_format_result", [("E116", 3, 36)]),
    ):
        (wd / NAME).write_text(cases[name], encoding="utf-8")
        rows = json.loads(run(binary, wd, NAME, CUTOVER, "--json").stdout)["errors"]
        require([(r["code"], r["line"], r["col"]) for r in rows] == expected, rows)
        for row in rows:
            require(row["binding"] == row["mutation"] == dict(file=NAME, line=row["line"], col=row["col"]), row)
        headers = text_headers(run(binary, wd, NAME, CUTOVER), NAME)
        errors = [(r["line"], r["col"], f"error[{r['code']}]: {r['msg']}".encode()) for r in rows]
        require(headers == errors, headers)


def descriptor_writes(binary, wd):
    choice = "if flag: &obj.item else: &direct"
    buffers = "if flag: left.as_str() else: other.as_str()"
    store = "alias[0]=next.as_str()"
    call = "replace(alias,next.as_str())"
    cases = (
        ("&obj.item", "ptr[0]", store, "next", "obj", 9),
        ("&obj.item", "ptr[0]", store, "left", "left", 10),
        (choice, "ptr[0]", store, "next", "alias", 9),
        (choice, buffers, store, "next", "alias", 9),
        (choice, "ptr[0]", call, "next", "alias", 9),
        (choice, "ptr[0]", "replace(s=next.as_str(),dst=alias)", "next", "alias", 9),
        ("&obj.item", "ptr[0]", call, "next", "obj", 9),
        (choice, "(&obj.item)[0]", store, "next", "obj", 9),
        ("&obj.item", "&ptr", "ptr=&direct", "next", "ptr", 9),
        ("identity(&obj.item)", "left.as_str()", store, "left", "left", 10),
        ("identity(&obj.item)", "ptr[0]", store, "next", "obj", 9),
    )
    source = "import std/str\nstruct Entry: item str\n"
    expected = []
    for i, (target, view, write, clear, writer, end) in enumerate(cases):
        source += f"""read{i}(left,other,next *str.Buf,flag bool) uses alloc mem:
 obj=Entry{{left.as_str()}}
 direct=other.as_str()
 ptr={target}
 held={view}
 alias=ptr
 {write}
 {clear}.clear()
 _=held
"""
        use = source.count("\n")
        expected.append((writer, use - 4, end + i * 9, use))
    source += """replace(dst *str,s str): *dst=s
identity(p *str) *str: p
nested() uses mem:
 data byte[2]
 slot=data[..]
 ptr=&slot
 held=data as const []byte
 ptr[0][0]=7
 _=held
"""
    use = source.count("\n")
    expected.append(("data", use - 2, use - 1, use))
    (wd / NAME).write_text(source, encoding="utf-8")
    rows = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    plain = run(binary, wd, NAME).stderr.splitlines()
    lines = []
    for row, (writer, start, end, use) in zip(rows, expected, strict=True):
        msg = f"use of 'held' invalidated by mutation of '{writer}'"
        require(row["code"] == "E130" and row["msg"] == msg, row)
        require(row["binding"] == dict(file=NAME, line=start, col=2), row)
        require(row["mutation"] == dict(file=NAME, line=end, col=2), row)
        require(row["timeline"] == events((BORROW, start, 2), (END, end, 2), (CONFLICT, use, 4)), row)
        lines.append(f"{NAME}:{use}:4: error[E130]: {msg}".encode())
        chain = f"borrow starts at {start}:2 -> borrow ends at {end}:2 -> conflict at {use}:4"
        lines.append(f"  timeline: {chain}".encode())
    require([s for s in plain if b"error[" in s or s.startswith(b"  timeline:")] == lines, plain)


def mixed_post_safety(binary, wd):
    source = """struct Owner: n uint
Owner.close(): n=0
consume(v Owner): v.close()
work():
 o=Owner{1}
 consume(o)
 _=o.n
main(): work()
"""
    for code, suffix, flags in (
        ("E105", "allocate() uses alloc: _=0\nother(): allocate()\n", ()),
        ("E135", "other() uses io: _=0\n", ("--freestanding",)),
        ("E136", "", ("--stack-limit", "1")),
    ):
        (wd / NAME).write_text(source + suffix, encoding="utf-8")
        rows = json.loads(run(binary, wd, NAME, "--json", *flags).stdout)["errors"]
        if not ([r["code"] for r in rows] == ["E123", code]):
            raise AssertionError(rows)
        if not (rows[0]["timeline"] == events((OWNER, 5, 2), (MOVE, 6, 10), (CONFLICT, 7, 4))):
            raise AssertionError(rows)
        if not ("timeline" not in rows[1]):
            raise AssertionError(rows)
        plain = run(binary, wd, NAME, *flags).stderr
        if not (b"  timeline: owner created at 5:2 -> owner moved at 6:10 -> conflict at 7:4" in plain):
            raise AssertionError(plain)


def callback_declaration(binary, wd):
    source = """import std/par
import std/str
work() uses alloc sync panic:
 lk=par.shared_lock(str.buf_from("hello"))
 saved="lit"
 cb Fn(*str.Buf) uses alloc = |b| { saved=b.as_str() }
 lk.mutate(cb)
 _=saved.len
"""
    (wd / NAME).write_text(source, encoding="utf-8")
    reason = "Callback declared here. Read the value or make an owned copy inside it."
    row, = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    require((row["code"], row["line"], row["col"]) == ("E130", 7, 2), row)
    require(row["origin"] == dict(file=NAME, line=6, col=2, reason=reason, chain=[]), row)
    text = run(binary, wd, NAME).stderr
    require(text.splitlines().count(f"{NAME}:6:2: note: {reason}".encode()) == 1, text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    names = {"owned_fn_pending_global_drop", "owned_fn_index_exit_drop"}
    cases = {case.name: case.code for case in build_cases()}
    sources = [(name, cases[name]) for name in sorted(names)]
    with tempfile.TemporaryDirectory(prefix="qq-borrow-timeline-") as folder:
        for binary in (args.qqc.resolve(), args.qq.resolve()):
            check(binary, Path(folder))
            later_iteration(binary, Path(folder))
            deferred_invalidation(binary, Path(folder), sources)
            mixed_post_safety(binary, Path(folder))
            callback_declaration(binary, Path(folder))
            escape_sites(binary, Path(folder))
            repeated_borrow_sites(binary, Path(folder), cases)
            non_borrow_headers(binary, Path(folder), cases)
        descriptor_writes(args.qq.resolve(), Path(folder))
    print("PASS paired ownership timelines and borrow notes and selfhost descriptor writes")
