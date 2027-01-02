"""Compile the suggested repair and check cleanup on every path."""

import json

from test_diag_timeline import BORROW, CONFLICT, CUTOVER, END, NAME, OWNER, events, require, run


def replacement_calls(binary, wd):
    path = wd / NAME
    owner = "struct Item: n uint\nItem.close(): n=0\nstruct Holder: item Item\n"
    for flags in ((), (CUTOVER,)):
        for param, place, arg, mod, init in (
            ("p *Item", "*p", "p", "mem", "2"),
            ("h *Holder", "h.item", "&h.item", "mem", "2"),
            ("mem *Item", "*mem", "mem", "slots", "2"),
            ("p *Item", "*p", "p", "slots", "mem"),
        ):
            use = "import std/mem" + (" as slots" if mod == "slots" else "")
            local = " mem=2\n" if init == "mem" else ""
            head = owner + f"put({param}):\n{local} next=Item{{{init}}}\n "
            path.write_text(head + f"{place}=next\n")
            row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            repair = f"_ = {mod}.replace({arg}, next)"
            require(row["code"] == "E123" and f"'{use}'" in row["msg"] and f"'{repair}'" in row["msg"], row)
            require(repair.encode() in run(binary, wd, NAME, *flags).stderr, row)
            path.write_text(use + "\n" + head + repair + "\n")
            run(binary, wd, NAME, *flags, status=0)
        head = "import std/vec\nstruct Graph: rows vec.Vec<vec.Vec<uint>>\n"
        head += "put(g *Graph, role uint, row vec.Vec<uint>) uses alloc: "
        path.write_text(head + "g.rows[role]=row\n")
        row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        repair = "g.rows.set(role, row)"
        require(row["code"] == "E123" and f"'{repair}'" in row["msg"] and "uses alloc" in row["msg"], row)
        require(repair.encode() in run(binary, wd, NAME, *flags).stderr, row)
        path.write_text(head + repair + "\n")
        run(binary, wd, NAME, *flags, status=0)
        path.write_text(head.replace("row vec.Vec<uint>", "row uint") + "g.rows[role]=row\n")
        rows = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        require(any(r["code"] == "E116" for r in rows) and all(".set(" not in r["msg"] for r in rows), rows)
        for src in ("import std/vec as mem\nput(p *mem.Vec<uint>, next mem.Vec<uint>) uses alloc: *p=next\n",
                    owner + "const mem=1\nput(p *Item, next Item): *p=next\n",
                    owner + "struct Bag: mem uint\nBag.put(p *Item, next Item): *p=next\n"):
            path.write_text(src)
            row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            repair = "_ = slots.replace(p, next)"
            require("import std/mem as slots" in row["msg"] and repair in row["msg"], row)
            path.write_text("import std/mem as slots\n" + src.replace("*p=next", repair))
            run(binary, wd, NAME, *flags, status=0)
        for stmt in ("take(item)\n *p=item", "*p=2"):
            path.write_text(owner + f"take(item Item): _=item\nput(p *Item, item Item):\n {stmt}\n")
            rows = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            require(any("moved" in r["msg"] or r["code"] == "E116" for r in rows), rows)
            require(all(".replace(" not in r["msg"] for r in rows), rows)
        for prior in ("item.close()", "defer item.close()", "take(item)", "if c: take(item)",
                      "take(item)\n item=Item{3}", "if c {take(item);return}"):
            src = ("import std/vec\n" + owner + "take(item Item): _=item\n"
                   f"put(v *vec.Vec<Item>, i uint, item Item, c bool):\n {prior}\n v[i]=item\n")
            path.write_text(src)
            rows = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            valid = prior.endswith(("Item{3}", "return}"))
            require(any("v.set(i, item)" in r["msg"] for r in rows) == valid, (prior, rows))
            if valid:
                path.write_text(src.replace("v[i]=item", "v.set(i, item)"))
                run(binary, wd, NAME, *flags, status=0)
        path.write_text(owner + "put(s []Item, i uint, item Item): s[i]=item\n")
        row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        require(row["code"] == "E123" and ".set(" not in row["msg"], row)
        path.write_text(owner + "put(p *Item, replacement Item): *p=Item{2}\n")
        row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        require("original right-hand side" in row["msg"] and "replacement" not in row["msg"], row)
        path.write_text("import std/mem\n" + owner + "put(p *Item, replacement Item): _ = mem.replace(p, Item{2})\n")
        run(binary, wd, NAME, *flags, status=0)
        path.write_text(owner + "put(p *Item, ok bool): *p=Item{ok}\n")
        rows = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        require(any(r["code"] == "E116" for r in rows) and all(".replace(" not in r["msg"] for r in rows), rows)
        src = "import std/str\nput(p *str.Buf, item str.Buf): *p=item\n"
        path.write_text(src)
        row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        repair = "_ = mem.replace(p, item)"
        require(row["code"] == "E123" and repair in row["msg"] and "uses alloc" in row["msg"], row)
        path.write_text("import std/mem\n" + src.replace(": *p=item", f" uses alloc: {repair}"))
        run(binary, wd, NAME, *flags, status=0)
        for imports, param, stmt, repair in (
            ("import std/mem", "p *Item", "*p=item", "_ = mem.replace(p, item)"),
            ("import std/vec", "v *vec.Vec<Item>", "v[0]=item", "v.set(0, item)"),
        ):
            head = imports + "\n" + owner.replace("close():", "close() uses io:") + f"put({param}, item Item)"
            path.write_text(head + ": " + stmt + "\n")
            row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            require(row["code"] == "E123" and repair in row["msg"] and "uses io" in row["msg"], row)
            path.write_text(head + " uses io: " + repair + "\n")
            run(binary, wd, NAME, *flags, status=0)
        for decl, ty, value in (
            ("struct File: n uint\nFile.close() uses io: print_u(n)\nstruct Book: f File", "Book", "Book{File{2}}"),
            ("struct Box<T>: value T\nBox<T>.close() uses io: print_u(1)", "Box<uint>", "Box<uint>{2}"),
        ):
            head = f"{decl}\nput(p *{ty})"
            path.write_text(head + f": *p={value}\n")
            row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            require(row["code"] == "E123" and "original right-hand side" in row["msg"]
                    and "uses io" in row["msg"], row)
            path.write_text("import std/mem\n" + head + f" uses io: _ = mem.replace(p, {value})\n")
            run(binary, wd, NAME, *flags, status=0)
        fresh = owner + "fresh(p *Item) Item { p.n+=1; Item{p.n} }\nput(p *Item):"
        path.write_text(fresh + " *p=fresh(p)\n")
        rows = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        replacement, = [r for r in rows if r["code"] == "E123"]
        if flags:
            require("save the original right-hand side" in replacement["msg"], rows)
        else:
            require(any(r["code"] == "E132" for r in rows) and "mem.replace" not in replacement["msg"], rows)
        path.write_text("import std/mem\n" + fresh + "\n value=fresh(p)\n _ = mem.replace(p, value)\n")
        run(binary, wd, NAME, *flags, status=0)
        # A discard would introduce an invalid automatic close. Return the
        # displaced element or transfer it to a distinct caller-owned slot.
        file = "struct File: n uint\nFile.close() uint: n\n"
        header = file + "put(p *?File, v File)"
        path.write_text(header + ": *p=v\n")
        row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        require(row["code"] == "E123" and "slot of the same type" in row["msg"]
                and "mem.swap(p, &v)" not in row["msg"], row)
        path.write_text("import std/mem\n" + header + " ?File:\n value ?File=v\n mem.swap(p, &value)\n value\n")
        run(binary, wd, NAME, *flags, status=0)
        head = "import std/vec\n" + file + "put(p *vec.Vec<File>, v File)"
        path.write_text(head + ": p[0]=v\n")
        row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        require(row["code"] == "E123" and "p.replace(0, v)" in row["msg"]
                and "return the old element" in row["msg"], row)
        path.write_text(head + " File: p.replace(0, v)\n")
        run(binary, wd, NAME, *flags, status=0)
        path.write_text(file + "put(p *File, replacement File):\n _=replacement.close()\n *p=File{9}\n")
        row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        require("initialize a distinct slot" in row["msg"] and "replacement" not in row["msg"], row)
        tagged = ("struct File: n uint\nstruct Tag: n uint\nTag.close() uses io: print_u(n)\n"
                  "pkg File.close(): tag=Tag{n}\n")
        for decl in (file, tagged):
            path.write_text(decl + "put(p *File, v File): *p=v\n")
            row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            require(row["code"] == "E123" and "mem.swap(p, &v)" in row["msg"] and "caller" in row["msg"], row)
            path.write_text("import std/mem\n" + decl + "put(p *File, v File) File:\n mem.swap(p, &v)\n v\n")
            run(binary, wd, NAME, *flags, status=0)
        path.write_text(file + "put(p *File):\n v=File{23}\n *p=v\n")
        row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        require("mem.swap(p, &v)" in row["msg"] and "old value in 'v'" in row["msg"], row)
        path.write_text("import std/mem\n" + file + "put(p *File) uint:\n v=File{23}\n mem.swap(p, &v)\n v.close()\n")
        run(binary, wd, NAME, *flags, status=0)
        # Both slots must be initialized and distinct. Exercise the caller
        # too so that a repair cannot alias its input or lose the old value.
        caller = """main():
 old=File{11}
 next=File{23}
 put(&old,&next)
 assert(old.close()==23)
 assert(next.close()==11)
"""
        src = "import std/mem\n" + file + "put(p, v *File): mem.swap(p, v)\n" + caller
        path.write_text(src)
        run(binary, wd, NAME, *flags, status=0)
        path.write_text(src.replace("&old,&next", "&old,&old"))
        row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
        expected = events((BORROW, 8, 6), (CONFLICT, 8, 11))
        if flags:
            expected = events((OWNER, 6, 2)) + expected
        require(row["code"] == "E132" and row["line"] == 8 and row["timeline"] == expected, row)
        # An unused generic close can leave its field untouched. State the
        # condition and identify which declaration needs the effect.
        for body, effect in (("drop_val(&value)", " uses io"), ("_=1", "")):
            head = "struct File: n uint\nFile.close() uses io: print_u(n)\nstruct Envelope<T>: value T\n"
            head += f"Envelope<T>.close(): {body}\nput(p *Envelope<File>, v Envelope<File>)"
            path.write_text(head + ": *p=v\n")
            row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            require(row["code"] == "E123" and "mem.replace(p, v)" in row["msg"], row)
            require("If close drops its fields, include 'uses io' when declaring effects on the enclosing function"
                    in row["msg"], row)
            path.write_text("import std/mem\n" + head + effect + ": _ = mem.replace(p, v)\n")
            run(binary, wd, NAME, *flags, status=0)
        head = "import std/vec\nstruct File: n uint\nFile.close() uses io: print_u(n)\n"
        for param, slot, repair in (
            ("*vec.Vec<File>", "*p", "_ = mem.replace(p, item)"),
            ("*vec.Vec<vec.Vec<File>>", "p[0]", "p.set(0, item)"),
        ):
            decl = head + f"put(p {param}, item vec.Vec<File>)"
            path.write_text(decl + f": {slot}=item\n")
            row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            require(row["code"] == "E123" and repair in row["msg"] and "uses alloc io" in row["msg"], row)
            imports = "import std/mem\n" if slot == "*p" else ""
            path.write_text(imports + decl + f" uses alloc io: {repair}\n")
            run(binary, wd, NAME, *flags, status=0)
        for kind, effect in (("vec.Vec<File>", "alloc io"), ("sync.Chan<File>", "alloc io sync"),
                             ("map.Map<uint,File>", ""), ("vec.VecIntoIter<File>", "")):
            imports = "import std/" + kind.split(".")[0] + "\n"
            head = imports + "struct File: n uint\nFile.close() uses io: print_u(n)\n"
            head += f"put(p *{kind}, v "
            path.write_text(head + f"{kind}): *p=v\n")
            row, = json.loads(run(binary, wd, NAME, *flags, "--json").stdout)["errors"]
            repair = "_ = mem.replace(p, v)" if effect else "mem.swap(p, v)"
            require(row["code"] == "E123" and f"'{repair}'" in row["msg"], row)
            require(repair.encode() in run(binary, wd, NAME, *flags).stderr, row)
            if effect:
                require(f"'uses {effect}'" in row["msg"], row)
                decl = f"{kind}) uses {effect}"
            else:
                require("mutable pointer" in row["msg"] and "receives the old value" in row["msg"], row)
                decl = f"*{kind})"
            path.write_text("import std/mem\n" + head + decl + ": " + repair + "\n")
            run(binary, wd, NAME, *flags, status=0)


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


def captured_descriptors(binary, wd):
    def check(source, *sites, writer="b"):
        (wd / NAME).write_text(source, encoding="utf-8")
        rows = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
        lines = []
        for row, (name, line, col, end, at) in zip(rows, sites, strict=True):
            msg = f"use of '{name}' invalidated by mutation of '{writer}'"
            require(row["code"] == "E130" and row["msg"] == msg, row)
            require(row["mutation"] == dict(file=NAME, line=end, col=at), row)
            require(row["timeline"] == events((END, end, at), (CONFLICT, line, col)), row)
            lines.append(f"{NAME}:{line}:{col}: error[E130]: {msg}")
            lines.append(f"{NAME}:{end}:{at}: note: borrow invalidated here")
            lines.append(f"  timeline: borrow ends at {end}:{at} -> conflict at {line}:{col}")
        plain = run(binary, wd, NAME).stderr.decode().splitlines()
        require([s for s in plain if s.startswith((NAME + ":", "  timeline:"))] == lines, plain)

    # The write through the record refreshes only the selected view.
    check("""import std/str
struct L: p *str
f() uses alloc:
 use b=str.buf_from("x")
 v=b.as_str()
 l=L{&v}
 _=|| { *l.p=b.as_str(); b.push("2"); _=v.len }
""", ("v", 7, 41, 7, 26))
    siblings = """import std/str
struct L: p,q *str
f() uses alloc:
 use b=str.buf_from("x")
 v=b.as_str()
 y=b.as_str()
 l=L{&v,&y}
 _=|| { b.push("a"); *l.p=b.as_str(); b.push("b"); _=v.len; _=y.len }
"""
    first = ("l", 8, 23, 8, 9)
    check(siblings, first, ("v", 8, 54, 8, 39), ("y", 8, 63, 8, 9))
    check(siblings.replace("L{&v,&y}", "L{q=&v,p=&y}"), first, ("v", 8, 54, 8, 9), ("y", 8, 63, 8, 39))
    # With no later write the record assignment is the event.
    check("""import std/str
struct L: p *str
f() uses alloc:
 use b=str.buf_from("x")
 v=b.as_str()
 l=L{&v}
 _=|| { *l.p=b.as_str(); _=v.len }
""", ("v", 7, 28, 7, 9), writer="l")
    # Replacing a view with an independent string keeps the later push unrelated.
    check(siblings.replace("=b.as_str();", '="k";'), first, ("v", 8, 47, 8, 9), ("y", 8, 56, 8, 9))
    # An intervening callback can retarget the field.
    check("""struct L: p *[]byte
f():
 b byte[2]
 y=b[..]
 l=L{&y}
 v []byte
 g=|| { l=L{&v} }
 g()
 _=|| { b[0]=1; *l.p=b[..]; _=y.len }
""", ("l", 9, 18, 9, 9), ("y", 9, 31, 9, 9))
    # A write through a sibling field does not change the underlying bytes.
    check("""struct L: p *[]byte,q *bool
f():
 b byte[2]
 y=b[..]
 q=false
 l=L{&y,&q}
 _=|| { b[0]=1; *l.p=b[..]; *l.q=true; b[0]=1; _=y.len }
""", ("l", 7, 18, 7, 9), ("l", 7, 30, 7, 9), ("y", 7, 50, 7, 40))
    # Neither a second assignment nor an argument that replaces the view
    # lets a subsequent append to the old buffer explain the conflict.
    check("""import std/str
struct L: p *str
f() uses alloc:
 use b=str.buf_from("x")
 y=b.as_str()
 l=L{&y}
 _=|| { *l.p=b.as_str(); y="x"; b.push("k"); _=y.len }
""", ("y", 7, 48, 7, 9))
    check("""import std/str
struct L: p *str
put(l L, r str) str:
 *l.p=r
 "k"
f() uses alloc:
 use b=str.buf_from("x")
 y=b.as_str()
 l=L{&y}
 _=|| { *l.p=b.as_str(); b.push(put(l,"x")); _=y.len }
""", ("y", 10, 48, 10, 9))
