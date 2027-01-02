"""Check which local a helper closes or replaces through a pointer field."""
from . import ALL_RT_INTERP_PROFILES, Case
from .implicit import _check, _run


# Put the destination just beyond the last individual parameter bit.
_PADDING = ",".join(f"n{i} uint" for i in range(62))
_ARGS = ",".join(f"n{i}={i}" for i in range(62))


_FIELD_COMPARISON = """import std/str
mut order=0
struct Entry: key,value str.Buf, id uint
Entry.close() uses alloc state:
 order=order*10+id
 key.close()
 value.close()
new_entry(id uint) Entry uses alloc state:
 order=order*10+id
 Entry{str.buf_from("ant"),str.buf_from("bee"),id+4}
marker() str uses state:
 order=order*10+3
 "bee"
main() int uses alloc state:
 if new_entry(1).key.as_str()==new_entry(2).value.as_str() || order!=1265: return 1
 order=0
 if marker()!=new_entry(2).value || order!=326: return 2
 order=0
 kept=new_entry(1)
 if kept.key!=new_entry(2).key.as_str() || order!=126: return 3
 order=0
 if new_entry(2).value!=marker() || order!=236: return 4
 0
"""


CASES = [
    Case("temporary_field_comparison", "temporal", "run", "pass", _FIELD_COMPARISON,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("temporary_field_comparison_cleanup", "temporal", "check", "pass", _FIELD_COMPARISON,
         check_flags=("--warn-leaks",), must_not_contain_re="E131", selfhost_strict=True),
    _run("scalar_copy_before_first_pointer", """struct Cell: tag uint
mut num=3
stamp(h *Cell) uses state: h.tag=num
main() uses state:
 h=Cell{0}
 stamp(&h)
 num=4
 copy=h
 assert(copy.tag==3)
"""),
    _run("stateful_scalar_sibling", """struct Cell: p *Leaf,tag uint
mut seen=0
bump(h *Cell,delta uint) uses state:
 seen+=delta
 h.tag+=delta
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  h=Cell{&a,2}
  bump(&h,3)
  finish(&h)
  assert(seen==3&&h.tag==5)
 assert(count==1&&trace==1)
"""),
    _run("guarded_relay_sibling", """struct Cell: p *Leaf
struct Nest: west,east Cell
mut chosen=Leaf{7}
redirect(take bool,h *Cell) uses state: if take: h.p=&chosen
relay(t *Nest,take bool) uses state: redirect(h=&t.west,take=take)
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  b=Leaf{3}
  t=Nest{Cell{&a},Cell{&b}}
  relay(&t,true)
  finish(&t.east)
  assert(count==1&&trace==3)
 assert(count==2&&trace==31)
"""),
    _check("conditional_holder_choice", """struct Cell: p *Leaf
mut chosen=Leaf{7}
redirect(h *Cell) uses state: h.p=&chosen
relay(h,k *Cell,take bool) uses state: redirect(if take: h else: k)
finish(h *Cell) uses state: h.p.close()
trial(take bool) uses state:
 a=Leaf{1}
 b=Leaf{3}
 h=Cell{&a}
 k=Cell{&b}
 relay(&h,&k,take)
 finish(&h)
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _run("separate_holder_outputs", """struct Cell: p *Leaf
mut chosen=Leaf{7}
mut other=Leaf{9}
redirect(h *Cell) uses state: h.p=&chosen
point(h *Cell) uses state: h.p=&other
relay(h,k *Cell) uses state:
 redirect(h)
 point(k)
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  b=Leaf{3}
  h=Cell{&a}
  k=Cell{&b}
  relay(k=&k,h=&h)
  finish(&h)
  finish(&k)
  assert(count==2&&trace==79)
 assert(count==4&&trace==7931)
"""),
    _check("default_guarded_relay", """struct Cell: p *Leaf
struct Nest: west,east Cell
mut chosen=Leaf{7}
redirect(h *Cell,take bool=true) uses state: if take: h.p=&chosen
relay(t *Nest) uses state: redirect(h=&t.west)
finish(h *Cell) uses state: h.p.close()
trial() uses state:
 a=Leaf{1}
 b=Leaf{3}
 t=Nest{Cell{&a},Cell{&b}}
 relay(&t)
 finish(&t.west)
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _check("guarded_wide_field_copy", f"""struct Pair: p,other *Leaf
pick(h *Pair) *Leaf: h.other
redirect(take bool,{_PADDING},h *Pair):
 if take: h.p=pick(h)
finish(h *Pair) uses state: h.p.close()
trial(take bool) uses state:
 a=Leaf{{1}}
 b=Leaf{{3}}
 h=Pair{{&a,&b}}
 redirect(h=&h,take=take,{_ARGS})
 finish(&h)
""", "err:E123",
           must_contain=("ambiguous cleanup target",)),
    _run("replace_initial_global", """struct Cell: p *Leaf
mut chosen=Leaf{7}
Cell.restore(x *Leaf): p=x
main() uses state:
 if true:
  a=Leaf{1}
  h=Cell{&chosen}
  h.restore(&a)
  chosen.n=8
  assert(h.p.n==1)
 assert(count==1&&trace==1)
"""),
    _check("restore_conditional_pointer", """struct Cell: p *Leaf
mut chosen=Leaf{7}
redirect(h *Cell) uses state: h.p=&chosen
Cell.restore(x *Leaf,take bool): if take: p=x
finish(h *Cell) uses state: h.p.close()
trial(take bool) uses state:
 a=Leaf{1}
 h=Cell{&a}
 redirect(&h)
 h.restore(&a,take)
 finish(&h)
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _run("reopen_nested_field", """struct Cell: p *Leaf
struct Nest: west,east Cell
mut chosen=Leaf{7}
redirect(h *Cell) uses state: h.p=&chosen
relay(t *Nest) uses state: redirect(&t.west)
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  b=Leaf{3}
  t=Nest{Cell{&a},Cell{&b}}
  relay(&t)
  finish(&t.west)
  t.west.p=&a
  finish(&t.west)
  assert(count==2&&trace==71)
 assert(count==3&&trace==713)
"""),
    _run("restore_pointer_method", """struct Cell: p *Leaf
mut chosen=Leaf{7}
redirect(h *Cell) uses state: h.p=&chosen
Cell.restore(x *Leaf): p=x
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  h=Cell{&a}
  redirect(&h)
  h.restore(&a)
  chosen.n=8
  finish(&h)
  assert(count==1&&trace==1)
 assert(count==1&&trace==1)
"""),
    _check("conditional_nested_assignment", """struct Cell: p *Leaf
struct Nest: cell Cell
mut chosen=Leaf{7}
redirect(t *Nest,take bool) uses state: if take: t.cell.p=&chosen
finish(h *Cell) uses state: h.p.close()
trial(take bool) uses state:
 a=Leaf{1}
 t=Nest{Cell{&a}}
 redirect(&t,take)
 finish(&t.cell)
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _run("copied_pointer_destination", """struct Cell: p *Leaf
struct Ref: cell *Cell
mut chosen=Leaf{7}
redirect(h *Cell) uses state: h.p=&chosen
relay(r Ref,take bool) uses state:
 _=take
 dst=r.cell
 dst=r.cell
 redirect(dst)
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  h=Cell{&a}
  relay(Ref{&h},true)
  finish(&h)
  assert(count==1&&trace==7)
 assert(count==2&&trace==71)
"""),
    _check("copied_pointer_conditional", """struct Cell: p *Leaf
struct Ref: cell *Cell
mut chosen=Leaf{7}
redirect(h *Cell) uses state: h.p=&chosen
relay(r Ref,take bool) uses state:
 dst=r.cell
 if take: redirect(dst)
finish(h *Cell) uses state: h.p.close()
trial(take bool) uses state:
 a=Leaf{1}
 h=Cell{&a}
 relay(Ref{&h},take)
 finish(&h)
main() uses state: trial(true)
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _run("reassigned_destination", """struct Cell: p *Leaf
mut chosen=Leaf{7}
redirect(h *Cell) uses state: h.p=&chosen
relay(h,k *Cell) uses state:
 h=k
 redirect(h)
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  b=Leaf{3}
  h=Cell{&a}
  k=Cell{&b}
  relay(&h,&k)
  finish(&k)
  assert(count==1&&trace==7)
 assert(count==3&&trace==731)
"""),
    _run("relay_global_cleanup", """struct Cell: p *Leaf
struct Nest: west,east Cell
mut chosen=Leaf{7}
redirect(h *Cell) uses state: h.p=&chosen
relay(t *Nest) uses state: redirect(&t.east)
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  b=Leaf{3}
  t=Nest{Cell{&a},Cell{&b}}
  relay(&t)
  finish(&t.east)
  assert(count==1&&trace==7)
 assert(count==3&&trace==731)
"""),
    _check("relay_conditional_cleanup", """struct Cell: p *Leaf
struct Nest: cell Cell
mut chosen=Leaf{7}
redirect(h *Cell,take bool) uses state: if take: h.p=&chosen
relay(t *Nest,take bool) uses state: redirect(&t.cell,take)
finish(h *Cell) uses state: h.p.close()
trial(take bool) uses state:
 a=Leaf{1}
 t=Nest{Cell{&a}}
 relay(&t,take)
 finish(&t.cell)
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _run("redirect_global_cleanup", """struct Cell: p *Leaf
mut chosen=Leaf{7}
redirect(h *Cell) uses state: h.p=&chosen
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  h=Cell{&a}
  redirect(&h)
  finish(&h)
  assert(count==1&&trace==7)
 assert(count==2&&trace==71)
"""),
    _check("conditional_global_cleanup", """struct Cell: p *Leaf
mut chosen=Leaf{7}
redirect(h *Cell,take bool) uses state: if take: h.p=&chosen
finish(h *Cell) uses state: h.p.close()
trial(take bool) uses state:
 a=Leaf{1}
 h=Cell{&a}
 redirect(&h,take)
 finish(&h)
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _run("unreachable_row_cleanup", """struct Cell: p *Leaf
finish(h *Cell[1]) uses state panic:
 return
 (*h)[0].p.close()
main() uses state panic:
 if true:
  a=Leaf{1}
  cells=[Cell{&a}]
  finish(&cells)
  assert(count==0)
 assert(trace==1 && count==1)
"""),
    _run("array_setter_cleanup", """struct Cell: p,peer *Leaf
redirect(h *Cell[1]) uses panic:
 next=(*h)[0].peer
 (*h)[0].p=next
finish(h *Cell[1]) uses state panic:
 _=(*h)[0].p.n
 (*h)[0].p.close()
main() uses state panic:
 if true:
  a=Leaf{1}
  b=Leaf{3}
  cells=[Cell{&a,&b}]
  redirect(&cells)
  finish(&cells)
  assert(trace==3 && count==1)
 assert(trace==31 && count==2)
"""),
    _check("conditional_setter_cleanup", """struct Cell: p,peer *Leaf
pick(h *Cell) *Leaf: h.peer
redirect(take bool,n uint,h *Cell):
 if take&&n==1: h.p=pick(h)
finish(h *Cell) uses state: h.p.close()
trial(take bool) uses state:
 a=Leaf{1}
 b=Leaf{3}
 h=Cell{&a,&b}
 redirect(h=&h,take=take,n=1)
 finish(&h)
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _run("indexed_close_pair", """struct Cell: p *Leaf
struct Table: rows Cell[2]
finish(h *Table) uses state panic:
 h.rows[0].p.close()
 h.rows[1].p.close()
trial(take bool) uses state panic:
 a=Leaf{1}
 b=Leaf{3}
 t=Table{[Cell{&a},Cell{&b}]}
 if take: finish(&t)
 record(9)
main() uses state panic:
 trial(true)
 assert(trace==139 && count==3)
 trial(false)
 assert(trace==139931 && count==6)
"""),
    _run("indexed_replace_owner", """struct Cell: p,q *Leaf
struct Table: rows Cell[1]
replace(p *Leaf,t *Table) uses state panic:
 t.rows[0].p.close()
 t.rows[0].p=p
 if t.rows[0].p.n==9: record(2)
main() uses state panic:
 if true:
  a=Leaf{1}
  b=Leaf{3}
  e=Leaf{9}
  t=Table{[Cell{&a,&b}]}
  replace(t=&t,p=&e)
  a=Leaf{7}
  assert(trace==12 && t.rows[0].q.n==3)
  t.rows[0].p.close()
  assert(trace==129 && count==3)
 assert(trace==12937 && count==5)
"""),
    _check("indexed_store_then_close", """struct Cell: p *Leaf
struct Table: rows Cell[1]
update(h *Table,p *Leaf) uses state panic:
 h.rows[0].p=p
 h.rows[0].p.close()
trial() uses state panic:
 a=Leaf{1}
 b=Leaf{3}
 h=Table{[Cell{&a}]}
 update(&h,&b)
 _=b.n
""", "err:E123", must_contain=("store before cleanup",)),
    _check("indexed_close_in_observer", """struct Cell: p *Leaf
struct Table: rows Cell[1]
mut current=Leaf{5}
note(n uint) uses state: current.close()
swap(h *Table,p *Leaf) uses state panic:
 h.rows[0].p.close()
 h.rows[0].p=p
 note(1)
trial() uses state panic:
 a=Leaf{1}
 b=Leaf{3}
 h=Table{[Cell{&a}]}
 swap(&h,&b)
""", "err:E123", must_contain=("cannot determine the owner after this cleanup",)),
    _check("indexed_sibling_address", """struct Cell: p *Leaf,s *uint
struct Table: rows Cell[1]
swap(h *Table,p *Leaf) uses state panic:
 h.rows[0].p.close()
 h.rows[0].p=p
trial() uses state panic:
 b=Leaf{3}
 a=Leaf{4}
 refs=[&a]
 h=Table{[Cell{&a,&refs[0].n}]}
 swap(&h,&b)
 _=h.rows[0].s
""", "err:E130", must_contain=("invalidated by mutation of 'a'",)),
    _check("indexed_closed_owner", """struct Cell: p *Leaf
struct Table: rows Cell[2]
finish(t *Table) uses state panic: t.rows[1].p.close()
trial() uses state panic:
 a=Leaf{1}
 b=Leaf{3}
 t=Table{[Cell{&a},Cell{&b}]}
 finish(&t)
 _=b.n
""", "err:E123", must_contain=("use of closed",)),
    _check("indexed_replaced_alias", """struct Cell: p *Leaf
struct Table: rows Cell[1]
replace(t *Table,p *Leaf) uses state panic:
 t.rows[0].p.close()
 t.rows[0].p=p
trial() uses state panic:
 a=Leaf{1}
 b=Leaf{3}
 t=Table{[Cell{&a}]}
 replace(&t,&b)
 h=t
 b.close()
 _=h.rows[0].p.n
""", "err:E130"),
    _run("method_global_cleanup", """struct Cell: p *Leaf
mut chosen=Leaf{7}
Cell.redirect() uses state: p=&chosen
finish(h *Cell) uses state: h.p.close()
main() uses state:
 if true:
  a=Leaf{1}
  h=Cell{&a}
  h.redirect()
  finish(&h)
  assert(count==1&&trace==7)
 assert(count==2&&trace==71)
"""),
]
