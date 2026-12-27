"""Paired ownership checks for closing and replacing a slot."""


def restore_cases(owner):
    # A helper may restore just one of several closed owners. Preserve exact wide slots.
    pad = ",".join(f"x{i}" for i in range(62)) + " uint,"
    wide = owner + f"""put({pad}a,b,z *Item,c bool):
 a.close()
 b.close()
 z.close()
 if c: *b=Item{{2}}
"""
    zeros = "0," * 62
    yield "restore_wide", wide + f"f(a,z *Item,c bool):\n b=Item{{1}}\n put({zeros}a,&b,z,c)\n", (("E123", 10),)
    yield "restore_siblings", wide + f"f(b *Item,c bool):\n a=Item{{1}}\n z=Item{{3}}\n put({zeros}&a,b,&z,c)\n", ()

    restore = owner + """put(p *Item,c bool):
 p.close()
 BODY
f(c bool):
 x=Item{1}
 put(&x,c)
"""
    for name, body in (
        ("branch", "if c: *p=Item{2}"),
        ("loop", "while c { *p=Item{2}; break }"),
        ("match", "match c { true: *p=Item{2} }"),
        ("short", "_=c && if c { *p=Item{2}; true } else: false"),
    ):
        yield "restore_" + name, restore.replace("BODY", body), (("E123", 8),)
    mixed = restore.replace("BODY", "if c: *p=Item{2}")
    yield "restore_drop", mixed.replace("p.close()", "drop_val(p)"), (("E123", 8),)
    yield "restore_both", mixed.replace("Item{2}", "Item{2} else: *p=Item{3}") + " _=x.n\n", ()
    yield "restore_reclose", restore.replace("BODY", "if c { *p=Item{2}; p.close() }"), ()
    after = restore.replace("p.close()", "if c: p.close() else: drop_val(p)")
    yield "restore_after", after.replace("BODY", "*p=Item{2}") + " _=x.n\n", ()
    for name, release in (("direct", "self.close()"), ("drop", "drop_val(self)")):
        source = mixed.replace("put(p *Item,", "Item.put(").replace("p.close()", release).replace("*p=", "*self=").replace("put(&x,", "x.put(")
        yield "restore_self_" + name, source, (("E123", 8),)
        yield "restore_self_both_" + name, source.replace("Item{2}", "Item{2} else: *self=Item{3}") + " _=x.n\n", ()

    pair = owner + "struct Pair: a,b Item\nstruct Wrap: pair Pair\n"
    # A prior close is useful only at the same slot, on each incoming path.
    for name, body, reject in (
        ("same", "p.a.close(); p.a=Item{1}", False),
        ("both", "if c { p.a.close() } else { drop_val(&p.a) }; p.a=Item{1}", False),
        ("sibling", "p.a.close(); p.b=Item{1}", True),
        ("branch", "if c { p.a.close() }; p.a=Item{1}", True),
        ("rebound", "p.a.close(); p=q; p.a=Item{1}", True),
        ("indirect", "r=&p; p.a.close(); *r=q; p.a=Item{1}", True),
        ("skipped", "if true { p.a.close() } else { p.a=Item{2} }; p.a=Item{1}", False),
        ("carried", "p.a.close(); for i..2 { p.a=Item{i} }", True),
    ):
        yield "field_" + name, pair + f"f(p,q *Pair,c bool) {{ {body} }}\n", (("E123", 5),) if reject else ()

    wide_pair = owner + f"struct Wide: {pad}x,y uint, a,b Item\n"
    for field, expected in (("a", ()), ("b", (("E123", 4),))):
        yield "field_wide_" + field, wide_pair + f"f(p *Wide) {{ p.{field}.close(); p.a=Item{{1}} }}\n", expected

    # A bare declaration and a use binding lack the ordinary per-field drop flag.
    for name, body, reject in (
        ("bare", "x Pair; if c { x.a=Item{1} }; x.a=Item{2}", True),
        ("complete", "x Pair; if c { x.a=Item{1} } else { x.a=Item{0} }; x.a=Item{2}", False),
        ("bare_array", "x Item[2]; if c { x[0]=Item{1} }; x[0]=Item{2}", True),
        ("other_index", "x Item[2]; if c { x[0]=Item{1} }; x[1]=Item{2}", False),
        ("local", "x=Pair{}; if c { x.a.close() }; x.a=Item{2}", False),
        ("managed", "use x=Pair{}; if c { x.a.close() }; x.a=Item{2}", True),
        ("managed_exact", "use x=Pair{}; x.a.close(); x.a=Item{2}", False),
    ):
        yield "slot_" + name, pair + f"f(c bool) {{ {body} }}\n", (("E123", 5),) if reject else ()

    for name, body, reject in (
        ("value", "with x; _=a.n", True),
        ("borrowed", "with p; a=Item{1}", True),
        ("owned", "with &x; a=Item{1}", False),
        ("copy", "r=&x; q=r; with q; a=Item{1}", True),
        ("nested", "with &w.pair; a=Item{1}", False),
    ):
        yield "replace_with_" + name, pair + f"f(x Pair,p *Pair,w Wrap) {{ {body} }}\n", (("E123", 5),) if reject else ()

    maybe = pair + """maybe(q *Item,c bool): if c: q.close()
probe(p Pair,c bool):
 maybe(&p.a,c)
 p.a=Item{2}
"""
    yield "helper_field", maybe, (("E123", 7),)
    yield "helper_field_cleanup", maybe + " p.a.close()\n", (("E123", 6), ("E123", 7))
    yield "helper_borrowed_field", maybe.replace("p Pair", "p *Pair").split(" p.a=")[0], ()

    # The index always runs. A failed index and an occupied optional both skip the RHS.
    assign = owner + """finish(p *Item) uint { p.close(); 0 }
index(c bool) uint!bad { c else bad; 0 }
put(p *Item,c bool) !bad:
 BODY
f(c bool):
 x=Item{1}
 put(&x,c) !bad: return
"""
    for name, body, may_skip in (
        ("index_failure", "a=[1,2]; a[index(c)?]=finish(p)", True),
        ("value_failure", "a=[1,2]; a[finish(p)]=index(c)?", False),
        ("lazy_value", "a ?uint=1; a??=finish(p)", True),
        ("lazy_index", "v ?uint=1; a=[v,v]; a[finish(p)]??=index(c)?", False),
    ):
        yield "assign_" + name, assign.replace("BODY", body), (("E123", 9),) if may_skip else ()
