"""Compile the suggested repair and check cleanup on every path."""

import json

from test_diag_timeline import BORROW, CONFLICT, CUTOVER, NAME, OWNER, events, require, run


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
