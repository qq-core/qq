"""Stores through record fields in indexed and returned values."""


def indexed_addresses():
    for label, edit, pointer, observed, conflict in (
        ("one", "", "left", "initial", False),
        ("row", "rows[0]=Entry{&right}", "right", "incoming", True),
        ("field", "rows[0].slot=&right", "left", "incoming", False),
        ("slice", "part=rows[..]\n part[0]=Entry{&right}", "right", "incoming", True),
        ("keep", "if choose: rows[0]=Entry{&right}", "left", "initial", True),
        ("either", "if choose: rows[0]=Entry{&right}", "right", "incoming", True),
    ):
        # Two identical calls use the same argument origins on every path.
        for wide in (False, True) if label in ('one', 'row') else (False,):
            forward = """
 through_slots(true,false,true,false,true,false,true,entries,next)
 through_slots(true,false,true,false,true,false,true,entries,next)
through_slots(pad0,pad1,pad2,pad3,pad4,pad5,pad6 bool,entries []Entry, next *Data):""" if wide else ""
            source = f"""mut initial=[1,2]
mut incoming=[3,4]
mut separate=[5,6]
struct Data: value *uint
struct Entry: slot **Data
replace(entries []Entry, next *Data):{forward}
 entry=entries[0]
 *entry.slot=next
inspect(choose bool,a,b,c *Data) uint uses state:
 a.value=&initial[0]
 b.value=&incoming[0]
 c.value=&separate[0]
 left=a
 right=c
 rows=[Entry{{&left}}]
 {edit}
 replace(rows[..],b)
 view={observed}[..]
 *{pointer}.value=1
 view[0]
"""
            expected = (("E130", len(source.splitlines()), 2),) if conflict else ()
            yield "pointer_slot_indexed_" + ("wide_" if wide else "") + label, source, expected


def returned_records(*, nested=False):
    # A returned record may have one loan for the entire value. A write
    # can be skipped inside the helper or by the caller.
    if nested:
        layout = "struct Slot: item *Item\nstruct Row: slot Slot"
        init, store, field = "slot=Slot{item=p}", "dst.slot=Slot{item=src}", "slot.item"
        checks = [("nested", "callee", "original"), ("nested_join", "caller", "original")]
    else:
        layout = "struct Row: item *Item"
        init, store, field = "item=p", "dst.item=src", "item"
        checks = [
            ("direct", "callee", "original"),
            ("alias", "alias", "original"),
            ("incoming", "alias", "incoming"),
            ("unrelated", "alias", "other"),
            ("replaced", "always", "original"),
            ("join", "caller", "original"),
        ]
    for label, route, owner in checks:
        write = "if replace: " + store if route in ("callee", "alias") else store
        args = "mode,replace,guard" if route == "caller" else "mode,replace"
        source = f"""struct Item: number uint
{layout}
wrap(p *Item) Row: Row{{{init}}}
choose(p *Item,mode bool) Row:
 if mode: return wrap(p)
 Row{{{init}}}
reference(row *Row) *Row: row
update(dst *Row,src *Item,replace bool):
 {write}
read({args} bool) uint:
 original=Item{{number=1}}
 incoming=Item{{number=2}}
 other=Item{{number=3}}
 row=choose(&original,mode)
"""
        if route == "alias":
            source += " ref=reference(&row)\n"
        arg = "ref" if route == "alias" else "&row"
        guard = "if guard: " if route == "caller" else ""
        source += f""" {guard}update({arg},&incoming,replace)
 saved=row.{field}
 {owner}=Item{{number=4}}
 saved.number
"""
        conflict = owner != "other" and route != "always"
        expected = (("E130", len(source.splitlines()), 2),) if conflict else ()
        yield "pointer_slot_returned_" + label, source, expected


def record_updates():
    # A field on the previous value can hide an incoming whole-record
    # loan. A required replacement must also retire the previous value.
    for label, target, source, route, owner, conflict in [
        ("incoming", "nested", "returned", "callee", "next", True),
        ("bypass", "nested", "returned", "caller", "next", True),
        ("complete", "whole", "returned", "always", "prior", False),
        ("copied", "whole", "literal", "always", "next", True),
    ]:
        nested = target == "nested"
        dest = "Bundle" if nested else "Cell"
        store = "dst.cell=src" if nested else "*dst=src"
        if route == "callee":
            store = "if change: " + store
        initial = "Bundle{cell=Cell{item=&prior}}" if nested else "choose(&prior,mode)"
        candidate = "choose(&next,mode)" if source == "returned" else "Cell{item=&next}"
        branch = "if gate: " if route == "caller" else ""
        read = "row.cell.item" if nested else "row.item"
        body = f"""struct Item: number uint
struct Cell: item *Item
struct Bundle: cell Cell
choose(x *Item,flag bool) Cell:
 if flag: return Cell{{item=x}}
 Cell{{item=x}}
write(dst *{dest},src Cell,change bool):
 {store}
read(mode,gate bool) uint:
 prior=Item{{number=1}}
 next=Item{{number=2}}
 row={initial}
 candidate={candidate}
 {branch}write(&row,candidate,mode)
 saved={read}
 {owner}=Item{{number=3}}
 saved.number
"""
        expected = (("E130", len(body.splitlines()), 2),) if conflict else ()
        yield "pointer_slot_record_" + label, body, expected

    # A required store can select either input. Neither edge alone
    # describes the final field.
    for label, owner, conflict in [
        ("first", "left", True),
        ("second", "right", True),
        ("old", "prior", False),
        ("conditional", "prior", True),
        ("constructed", "prior", False),
        ("both", "prior", False),
        ("qualified", "prior", False),
        ("mixed", "right", True),
    ]:
        pointer = "const *Item" if label in ("qualified", "mixed") else "*Item"
        args = "&row,&left,&right,pick,update"
        before = ""
        if label == "mixed":
            before = "right_ref const *Item=&right\n "
            args = "&row,&left,right_ref,pick,update"
        if label == "qualified":
            args = "y=&right,x=&left,dst=&row,pick=pick,update=update"
        write = "dst.cell=Cell{item=if pick: x else: y}"
        if label == "qualified":
            write = "*dst=Bundle{cell=Cell{item=if pick: x else: y}}"
        elif label == "conditional":
            write = "if update: " + write
        elif label in ("constructed", "both"):
            write = "*dst=Bundle{cell=Cell{item=x}}"
            if label == "both":
                write = f"if update: {write}\n else: {write}"
        body = f"""struct Item: number uint
struct Cell: item {pointer}
struct Bundle: cell Cell
choose(x *Item,flag bool) Bundle:
 if flag: return Bundle{{cell=Cell{{item=x}}}}
 Bundle{{cell=Cell{{item=x}}}}
write(dst *Bundle,x,y {pointer},pick,update bool):
 {write}
read(pick,update bool) uint:
 prior=Item{{number=1}}
 left=Item{{number=2}}
 right=Item{{number=3}}
 row=choose(&prior,pick)
 {before}write({args})
 saved=row.cell.item
 {owner}=Item{{number=4}}
 saved.number
"""
        expected = (("E130", len(body.splitlines()), 2),) if conflict else ()
        yield "pointer_slot_choice_" + label, body, expected


def table_slots():
    yield from indexed_addresses()
    yield from returned_records()
    yield from returned_records(nested=True)
    yield from record_updates()
