"""Ordinary E130 may reuse a graph origin only when the receiver is unambiguous."""

import json

from test_diag_timeline import BORROW, CLEANUP, CONFLICT, END, NAME, OWNER, events, require, run


def receiver_args(binary, wd):
    def check(source, expected):
        (wd / NAME).write_text(source, encoding="utf-8")
        row, = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
        require(row["code"] == "E130" and row["timeline"] == expected, row)

    for call, direct in (
        ('text.push("!")', True), ('text.push(s="!")', True), ("text.push_byte(33)", True),
        ('if flag: text.push("!")', False), ("text.push(other.as_str())", False),
    ):
        short = events((BORROW, 4, 2), (END, 5, 11 if call.startswith("if") else 2), (CONFLICT, 6, 4))
        full = events((OWNER, 3, 2), (BORROW, 4, 7), (END, 5, 2), (CONFLICT, 6, 4))
        check(f"""import std/str
run(flag bool,other const *str.Buf) uses alloc:
 use text=str.buf_from("ok")
 part=text.as_str()
 {call}
 _=part.len
""", full if direct else short)

    # A direct helper can name the same owner. Keep the deferred read and its registration distinct.
    for call, direct in (('grow(b,"!")', True), ('grow(s="!",p=b)', True),
                         ('grow(b,other)', False), ('if flag: grow(b,"!")', False)):
        end = (END, 6, 11 if call.startswith("if") else 2)
        expected = (events((BORROW, 4, 4), end, (CONFLICT, 5, 13), (CLEANUP, 5, 2)) if direct
                    else events((BORROW, 4, 2), end, (CONFLICT, 5, 13)))
        check(f"""import std/str
grow(p *str.Buf,s str) uses alloc: p.push(s)
run(b *str.Buf,other str,flag bool) uses alloc io:
 t=b.as_str()
 defer puts(t)
 {call}
""", expected)

    # A named argument can skip a default on either side of the borrow.
    scalar = "n uint=0"
    other = "n const []uint=[]"
    for view, write in ((scalar, scalar), (scalar, other), (other, scalar)):
        start = [(OWNER, 6, 2), (BORROW, 7, 7)] if view == write else [(BORROW, 7, 2)]
        check(f"""struct Box: field uint[1]
Box.close(): _=field[0]
Box.view({view},z uint=2) const []uint: field[..]
Box.touch({write},z uint=2): field[0]=1
run():
 use box=Box{{[4]}}
 text=box.view(z=1)
 box.touch(z=1)
 _=text.len
""", events(*start, (END, 8, 2), (CONFLICT, 9, 4)))
