"""Check whether writing through a scoped callback arms exactly the intended cleanup."""
import argparse
import os
from tempfile import TemporaryDirectory

from cases.conditional_cleanup import CASES as CONDITIONAL
from cases.implicit import _check, _run
from cases.optional_cleanup import CASES as OPTIONAL
from cases.scoped_pointer_cleanup import CASES as POINTERS
from safety_matrix import DEFAULT_SELFHOST, STD_DIR, run_case


CASES = [
    _run("pointer_iface_direct", """iface Writer: put(dst,src *Leaf)
struct Sink: n uint
Sink.put(dst,src *Leaf): dst.n=n+src.n
read(p const *Leaf): _=p.n
fill(check fn(const *Leaf)) uses state:
 a Leaf
 b Leaf
 s=Sink{7}
 w Writer=&s
 w.put(src=&b,dst=&a)
 c Leaf
 p=&c
 w.put(src=&a,dst=p)
 q=&b
 check(q)
 assert(a.n==7&&b.n==0&&c.n==14)
main() uses state:
 fill(read)
 assert(count==2&&trace==147)
"""),
    _check("ambiguous_first_write", """invoke(f Fn()): f()
fill(other bool) uses state:
 a Leaf
 b Leaf
 p=&a
 if other: p=&b
 invoke(|| {p.n=7})
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("captured_field_close", """struct Link: p *Leaf
invoke(f Fn() uses state) uses state: f()
fill() uses state:
 x Leaf
 box=Link{&x}
 invoke(|| {q=box.p; q.n=7; q.close()})
""", "err:E123", must_contain=("cannot close captured variable 'box'",)),
    _check("captured_field_alias", """struct Link: p *Leaf
invoke(f Fn() uses state) uses state: f()
pair(a,b *Leaf): a.n=b.n
fill() uses state:
 x Leaf
 box=Link{&x}
 invoke(|| {q=box.p; q.n=7; pair(q,q)})
""", "err:E132", must_contain=("cannot borrow 'box' as mutable",)),
    _check("captured_reentry", """fill() uses state:
 x Leaf
 y=Leaf{4}
 p=&x
 f Fn(bool)=|swap| {
  if swap {p=&y; return}
  p.n=7
 }
 f(true)
 f(false)
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("captured_nested_reentry", """invoke(f Fn(),run bool): if run: f()
fill() uses state:
 x Leaf
 y=Leaf{4}
 p=&x
 f Fn(bool)=|run| {
  invoke(|| {p.n=7},run)
  p=&y
 }
 f(false)
 f(true)
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("captured_nested_storage", """struct Pair: a,b *Leaf
invoke(f Fn(),run bool): if run: f()
fill(run bool) uses state:
 x Leaf
 y Leaf
 box=Pair{a=&x b=&y}
 invoke(|| {
  p=&box
  invoke(|| {p.a=p.b},run)
  box.a.n=7
 },true)
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("captured_nested_live", """struct Pair: a,b *Leaf
invoke(f Fn(),run bool): if run: f()
fill(run bool) uses state:
 x=Leaf{3}
 y=Leaf{4}
 box=Pair{a=&x b=&y}
 z Leaf
 invoke(|| {
  z.n=5
  invoke(|| {if run {box.a=box.b}},true)
  box.a.n=7
 },true)
main() uses state:
 fill(false)
 assert(count==3&&trace==547)
 count=0
 trace=0
 fill(true)
 assert(count==3&&trace==573)
"""),
    _run("captured_tuple_swap", """invoke(f Fn(),run bool): if run: f()
fill(run bool) uses state:
 x Leaf
 y Leaf
 pair=(&x,&y)
 left,right=pair
 left,right=(right,left)
 invoke(|| {left.n=5},run)
 invoke(|| {right.n=7},true)
main() uses state:
 fill(false)
 assert(count==1&&trace==7)
 count=0
 trace=0
 fill(true)
 assert(count==2&&trace==57)
"""),
    _run("captured_tuple_forward", """invoke(f Fn(),run bool): if run: f()
fill(run bool) uses state:
 x Leaf
 y=Leaf{4}
 slots=(&x.n,&y.n)
 invoke(|| {
  left,_=slots
  act Fn(bool)=|take| {if take { *left=6 }}
  act(true)
  act(false)
 },run)
main() uses state:
 fill(false)
 assert(count==1&&trace==4)
 fill(true)
 assert(count==3&&trace==446)
"""),
    _check("captured_tuple_branch", """struct Link: dst *Leaf
pack(h Link) (*Leaf,uint):
 p=h.dst
 return (p,0)
invoke(f Fn()): f()
fill(run bool) uses state:
 x Leaf
 y Leaf
 slots=(&x,&y)
 if run: slots.0=pack(Link{&y}).0
 left,_=slots
 invoke(|| {left.n=7})
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("captured_tuple_repeat", """fill() uses state:
 x Leaf
 y Leaf
 slots=(&x,&y)
 left,right=slots
 left,right=(right,right)
""", "err:E132"),
    _run("captured_getter_pair", """struct Pair: first,second *Leaf
pick(p *Pair) (uint,*Leaf):
 leaf=p.second
 return (0,leaf)
invoke(f Fn()): f()
fill(run bool) uses state:
 x Leaf
 y Leaf
 z Leaf
 left=Pair{first=&x second=&y}
 right=Pair{first=&z second=&y}
 p=if run: pick(&left).1 else: pick(&right).1
 invoke(|| {p.n=7})
main() uses state:
 fill(false)
 assert(count==1&&trace==7)
 fill(true)
 assert(count==2&&trace==77)
"""),
    _check("captured_getter_either", """struct Link: dst *Leaf
pick(a *Leaf,h *Link,run bool) *Leaf:
 if run: return h.dst
 return a
invoke(f Fn()): f()
fill(run bool) uses state:
 x Leaf
 y Leaf
 h=Link{&y}
 p=pick(&x,&h,run)
 invoke(|| {p.n=7})
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("captured_getter_nested", """struct Link: dst *Leaf
struct Outer: slot Link
pick(a *Leaf,h Link,run bool) Outer:
 if run: return Outer{Link{h.dst}}
 return Outer{Link{a}}
invoke(f Fn()): f()
fill(run bool) uses state:
 x Leaf
 y Leaf
 p=pick(&x,Link{&y},run).slot.dst
 invoke(|| {p.n=7})
""", "err:E123", must_contain=("ambiguous first write",)),
    _run("captured_method_tuple", """struct Holder: a,b *Leaf
struct Envelope: h *Holder
Holder.pick() (*Leaf,*Leaf): return (a,b)
invoke(f Fn()): f()
fill() uses state:
 x Leaf
 y Leaf
 h=Holder{a=&x b=&y}
 box=Envelope{&h}
 p=box.h.pick().1
 invoke(|| {p.n=7})
main() uses state:
 fill()
 assert(count==1&&trace==7)
"""),
    _check("captured_method_choice", """Leaf.slot(a *uint,run bool) *uint:
 if run: return &n
 return a
invoke(f Fn()): f()
fill(run bool) uses state:
 x Leaf
 y Leaf
 p=x.slot(&y.n,run)
 invoke(|| {*p=7})
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("captured_getter_late", """invoke(act Fn() uses state,run bool) uses state: if run: act()
struct Link: dst *Leaf
get(h *Link) *Leaf:
 p=h.dst
 q=p
 return q
trial(run bool,x *Leaf) uses state:
 h=Link{x}
 p=get(&h)
 y Leaf
 if run: p=&y
 invoke(|| {p.n=7},true)
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("captured_pointer_slot", """invoke(act Fn() uses state,run bool) uses state: if run: act()
struct Slots: a,b *uint
pick(h *Slots,run bool) **uint:
 if run: return &h.b
 return &h.a
trial(run bool) uses state:
 x Leaf
 y Leaf
 h=Slots{a=&x.n b=&y.n}
 slot=pick(&h,run)
 p=*slot
 invoke(|| {*p=7},true)
""", "err:E123", must_contain=("ambiguous first write",)),
    _check("captured_tuple_conflict", """invoke(f Fn()): f()
fill() uses state:
 x Leaf
 y Leaf
 pair=(&x,&y)
 pair.1=pair.0
 p,q=pair
 invoke(|| {
  a=p
  b=q
  a.n=5
  b.n=7
 })
""", "err:E130", must_contain=("use of 'b' invalidated",)),
    _check("captured_pointer_conflict", """struct Links: a,b *Leaf
invoke(f Fn()): f()
fill() uses state:
 x=Leaf{3}
 y Leaf
 pair=Links{a=&x b=&y}
 p=pair.a
 invoke(|| {
  q=pair.a
  r=p
  q.n=5
  r.n=7
 })
""", "err:E130", must_contain=("use of 'r' invalidated by mutation of 'p'",)),
    _check("captured_alias_conflict", """struct Links: a,b *Leaf
invoke(f Fn()): f()
fill() uses state:
 x=Leaf{3}
 y=Leaf{4}
 pair=Links{a=&x b=&y}
 pair.b=pair.a
 invoke(|| {
  q=pair.a
  r=pair.b
  q.n=5
  r.n=7
 })
""", "err:E130", must_contain=("use of 'r' invalidated by mutation of 'pair'",)),
    _run("captured_alias_redirect", """struct Links: a,b *Leaf
invoke(f Fn(),run bool): if run: f()
trial(run bool) uses state:
 x Leaf
 y Leaf
 pair=Links{a=&x b=&y}
 pair.b=pair.a
 f Fn()=|| {
  invoke(|| {pair.a=pair.b},run)
  pair.a.n=7
 }
 f()
 f()
main() uses state:
 trial(false)
 assert(count==1&&trace==7)
 trial(true)
 assert(count==2&&trace==77)
"""),
    _run("captured_record_store", """struct Links: a,b *Leaf
invoke(f Fn()): f()
trial(write bool) uses state:
 x Leaf
 y Leaf
 pair=Links{a=&x b=&y}
 p=&pair
 invoke(|| {
  *p=Links{a=&y b=&x}
  if write: p.b.n=7
 })
main() uses state:
 trial(false)
 assert(count==0)
 trial(true)
 assert(count==1&&trace==7)
"""),
    _run("captured_pointer_fields", """struct Links: a,b *Leaf
invoke(f Fn(),run bool): if run: f()
trial(run bool) uses state:
 x Leaf
 y Leaf
 z Leaf
 untouched Leaf
 pair=Links{a=&x b=&y}
 p=&untouched
 invoke(|| {
  q=pair.b
  q.n=3
  p=&z
  r=&p.n
  *r=5
 },run)
main() uses state:
 trial(false)
 assert(count==0)
 trial(true)
 assert(count==2&&trace==53)
"""),
    _run("captured_aliases", """iface Setter: set(n uint)
Leaf.set(n uint): self.n=n
write(p *Leaf): p.n=5
invoke(f Fn(),run bool): if run: f()
fill(run bool) uses state:
 a Leaf
 b Leaf
 c Leaf
 d Leaf
 e Leaf
 untouched Leaf
 p=&a
 p.n=1
 q=&untouched
 invoke(|| {
  q=&b
  q.set(2)
  r=&untouched
  r=&c
  r.n=3
  s=&d
  invoke(|| {w Setter=s; w.set(4)},true)
 },run)
 last=&e
 defer write(last)
main() uses state:
 fill(false)
 assert(count==2&&trace==51)
 fill(true)
 assert(count==7&&trace==5154321)
"""),
    _run("captured_init", """Leaf.set(n uint): self.n=n
struct Task: act Fn(bool) uint!bad(uint)
Task.twice(run bool):
 if run:
  a=act(true) catch bad(i): i
  b=act(false) catch bad(i): i
  assert(a==4&&b==5)
invoke(f Fn()): f()
test_path(run,write bool) uses state:
 x Leaf
 y Leaf
 z Leaf
 job=Task{|first| {
  if !first: fail bad(5)
  x.n=1
  invoke(|| {if write {y.set(2)}})
  assert(z.n==0)
  fail bad(4)
 }}
 job.twice(run)
 x=Leaf{3}
main() uses state:
 test_path(false,true)
 assert(trace==3&&count==1)
 test_path(true,false)
 assert(trace==313&&count==3)
 test_path(true,true)
 assert(trace==313123&&count==6)
"""),
    _run("captured_iface", """iface Runner: launch(write bool)
struct Task: act Fn(bool)
Task.launch(write bool): act(write)
Task.install(f Fn(bool)): act=f
struct Holder: task Runner
struct Slot: next ?Runner
Slot.close() uses state: record(9)
try_run(next ?Runner): if task=next: task.launch(true)
invoke(f Fn()): f()
dispatch(run,write bool) uses state:
 x Leaf
 y Leaf
 z Leaf
 a=Task{|_| {}}
 a.install(|go| {invoke(|| {if go {defer {x.n=2}}})})
 b=Task{|go| {if go {y.n=3};assert(z.n==0)}}
 empty Slot
 try_run(empty.next)
 first Runner=&a
 holder=Holder{&b}
 second=&holder
 if run:
  first.launch(write)
  second.task.launch(!write)
 x=Leaf{4}
main() uses state:
 dispatch(false,true)
 assert(trace==4&&count==1)
 dispatch(true,false)
 assert(trace==434&&count==3)
 dispatch(true,true)
 assert(trace==43424&&count==5)
"""),
    _check("iface_conditional_close", """iface Handler: take(p *Leaf) uses state
struct Sink: on bool
Sink.take(p *Leaf) uses state: if on: p.close()
f(ok bool) uses state:
 x=Leaf{1}
 s=Sink{ok}
 h Handler=&s
 h.take(&x)
""", "err:E123", must_contain=("helper may leave 'x' only conditionally closed",)),
    *CONDITIONAL,
    *OPTIONAL,
    *POINTERS,
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=DEFAULT_SELFHOST)
    qq = os.path.abspath(parser.parse_args().qq)
    settings = dict(os.environ, QQ_STD=os.path.abspath(os.environ.get("QQ_STD", STD_DIR)))
    if not CASES or len({case.name for case in CASES}) != len(CASES):
        parser.error("expected a nonempty suite with distinct case names")
    failed = 0
    with TemporaryDirectory() as folder:
        for case in CASES:
            result = run_case(qq, "selfhost", case, folder, settings, allow_xfail=False)
            if not result.ok:
                failed += 1
                print(f"FAIL {case.name} {result.summary} {result.detail}")
    print(f"{len(CASES) - failed}/{len(CASES)} selfhost scoped capture cleanup cases passed")
    return int(failed != 0)


if __name__ == "__main__":
    raise SystemExit(main())
