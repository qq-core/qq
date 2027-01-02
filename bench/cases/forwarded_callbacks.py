from . import ALL_RT_INTERP_PROFILES, Case
from .closures import _RECEIPT

_FORWARD = """apply(f Fn() uint uses io net) uint uses ..f: f()
work() uint uses io { print_u(5); 5 }
pure() uint: 7
"""

_OWNING_ERROR = """import std/str
import std/vec

mut _closed uint=0

struct Text: value str.Buf
struct List: value vec.Vec<uint>

Text.close() uses alloc state:
 _closed=_closed*10+1
 value.close()

List.close() uses alloc state:
 _closed=_closed*10+2
 value.close()

relay<T>(cb Fn() uint!bad(T) uses alloc io) uint!detail(T) uses ..cb:
 cb() catch {bad(value): fail detail(value)}

indirect<T>(cb Fn() uint!bad(T) uses alloc io) uint!detail(T) uses ..cb:
 relay(||cb()?)?

quiet() uint uses alloc state:
 n=indirect(cb=text) catch detail(item): item.value.len
 assert(n==4&&_closed==1)
 n=indirect(list) catch detail(item): item.value[2]
 assert(n==7&&_closed==12)
 indirect(text) catch _:
  assert(_closed==121)
  99

loud() uint uses alloc state io:
 indirect(text_loud) catch detail(item): item.value.len

main() uses alloc state io:
 assert(quiet()==99)
 assert(loud()==4&&_closed==1211)

text() uint! uses alloc: fail bad(Text{str.buf_from("four")})
list() uint! uses alloc: fail bad(List{vec.from<uint>([3,5,7])})
text_loud() uint! uses alloc io:
 print_u(17)
 text()?
"""

_BRANCH = """\
type Lookup=short(uint)
first(n uint) uint!Lookup: n+3
second(n uint) uint!Lookup uses io:
 if n==0: fail short(9)
 n+6
apply(f Fn(uint) uint!Lookup uses io net,n uint) uint!Lookup uses ..f: f(n)?
pick(flag bool,n uint,a Fn(uint) uint!Lookup uses io net,b Fn(uint) uint!Lookup uses io net) uint!Lookup uses ..a ..b:
 if n==2: return (if flag: a else: b)(n)?
 chosen=if flag: a else: b
 job=match n {0: b, _: chosen}
 apply(job,n)?
value(flag bool,n uint) uint uses io:
 pick(flag,n,first,second) catch {short(size): size}
main() uses io:
 assert(value(true,1)==4)
 assert(value(false,1)==7)
 assert(value(true,0)==9)
 assert(value(false,2)==8)
"""


_ADAPTER_CHOICE = """select(take_left bool,left,right Fn(int) int uses io net) int uses ..left ..right:
 first=|x int|left(x)+2
 second=|x int|right(x)-3
 chosen=if take_left: first else: second
 value=chosen(7)
 inline=if take_left: |x int|left(x)+2 else: |x int|right(x)-5
 value+inline(7)

main():
 assert(select(true,|n|n+4,|n|n*2)==26)
 assert(select(false,|n|n+4,|n|n*2)==20)
"""

CASES = [
    Case("closure_adapter_choice", "cap", "run", "pass", _ADAPTER_CHOICE,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("closure_adapter_choice_extra", "cap", "check", "err:E105",
         "offset() int uses io: 5\n" + _ADAPTER_CHOICE.replace("right(x)-5", "right(x)-offset()"),
         must_contain=("undeclared effect(s): io",), selfhost_strict=True),
    Case("closure_adapter_choice_declared", "cap", "check", "err:E105",
         _ADAPTER_CHOICE.replace("chosen=", "chosen Fn(int) int uses io net="),
         selfhost_strict=True),
    Case("closure_forwarded_choice", "cap", "run", "pass", _BRANCH,
         profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
    Case("closure_forwarded_choice_stored", "cap", "check", "err:E105",
         _BRANCH.replace(" chosen=if flag: a else: b",
                         " stored Fn(uint) uint!Lookup uses io net=b\n chosen=if flag: a else: stored"),
         must_contain=("function 'pick'", "io net"), selfhost_strict=True),
    Case("closure_forwarded_choice_write", "cap", "check", "err:E105",
         _BRANCH.replace(" apply(job,n)?", " job=a\n apply(job,n)?"),
         must_contain=("function 'pick'", "io net"), selfhost_strict=True),
    Case(
        "closure_forwarded_owning_error", "cap", "run", "pass", _OWNING_ERROR,
        profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "closure_forwarded_owning_error_missing_io", "cap", "check", "err:E105",
        _OWNING_ERROR.replace("loud() uint uses alloc state io:", "loud() uint uses alloc state:"),
        must_contain=("function 'loud' performs undeclared effect(s): io",), selfhost_strict=True,
    ),
    Case(
        "closure_forwarded_call", "cap", "run", "pass",
        _FORWARD + """relay(g Fn() uint uses io net) uint uses ..g { a=g; apply(|| a()) }
generic<T>(n T,g Fn(T) T uses io net) T uses ..g: g(n)
choose(b bool) uint uses io: apply(if b: work else: pure)
ignore(g Fn() uint uses io) uint uses ..g: 1
run() uint uses io:
 h Fn() uint uses io=work
 ignore(h)+relay(pure)
main() uses io panic:
 assert(run()==8 && choose(false)==7 && choose(true)==5)
 assert(relay(work)==5 && generic<uint>(3,|n| n+work())==8)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "closure_forwarded_global_pure", "cap", "run", "pass",
        _FORWARD + """_pure_child() uint: apply(pure)
_pure_relay() uint: _pure_child()
plain(f Fn() uint) uint: f()
mut named uint=apply(pure)
mut literal=apply(|| 8)
mut relayed uint=_pure_relay()
mut plain_named=plain(pure)
main() uses state panic: assert(named==7 && literal==8 && relayed==7 && plain_named==7)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "closure_forwarded_global_cleanup_recheck", "cap", "run", "trap:0x01",
        """mut marker uint=3
struct Trap: n uint
Trap.close() uses mem:
 p=&n
 assert(p[0]==0)
mut saved=trust { Trap{7}.n }
struct Trigger: n uint
Trigger.close() uses state: marker+=n
_trigger():
 t=Trigger{2}
 _=t.n
main() uint uses state:
 _trigger()
 if saved==7&&marker==5: 19 else: 23
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    *[Case("closure_forwarded_global_" + form, "cap", "check", "err:E105",
           _FORWARD + body, selfhost_strict=True,
           must_contain=("global 'saved' initializer performs disallowed effect(s): io.",))
      for form, body in (
          ("named", "mut saved uint=apply(work)\n"),
          ("relayed", "_child() uint: apply(work)\n_relay() uint: _child()\nmut saved uint=_relay()\n"),
          ("late_named", "_child() uint: apply(work)\nmut saved uint=apply(_child)\n"),
          ("late_literal", "_child() uint: apply(work)\nmut saved uint=apply(|| _child())\n"),
          ("typed_catch", "_relay() uint: apply(work)\nraise() uint!bad(uint): fail bad(7)\n"
           "mut saved=raise() catch bad(n): n+_relay()\n"),
      )],
    *[Case("closure_forwarded_global_two_" + order, "cap", "check", "err:E105",
           _RECEIPT + _FORWARD + "_cleanup() uint { r=Receipt{7}; r.n }\n"
           "_relay() uint: apply(work)\nraise() uint!bad(uint): fail bad(7)\n" + "\n".join(declarations),
           must_contain=("global 'cleanup' initializer performs disallowed effect(s): io.",
                         "global 'callback' initializer performs disallowed effect(s): io."),
           min_count=2, selfhost_strict=True)
      for order, declarations in (
          ("cleanup_first", ("mut cleanup=_cleanup()", "mut callback=raise() catch bad(n): n+_relay()")),
          ("callback_first", ("mut callback=raise() catch bad(n): n+_relay()", "mut cleanup=_cleanup()")),
      )],
    Case(
        "closure_forwarded_fallible_result", "cap", "run", "pass",
        """import std/str

render(n uint) str.Buf!bad(uint) uses alloc io:
 if n==0: fail bad(9)
 print_u(n)
 out=str.buf_new()
 out.push("ok")
 out

apply(n uint,cb Fn(uint) str.Buf!bad(uint) uses alloc io) str.Buf!bad(uint) uses ..cb:
 cb(n)?

run() uint uses alloc io:
 use out=apply(2,render) catch { bad(n): return n }
 if out.as_str()!="ok": return 1
 extra=5
 use other=apply(5,|n| render(n-extra)?) catch { bad(n): return n }
 other.len

main() uses alloc io panic: assert(run()==9)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "closure_forwarded_bare_name", "cap", "check", "err:E101",
        """run(f Fn() uint) uint uses f: f()
""", must_contain=("unknown effect 'f'",), selfhost_strict=True,
    ),
    Case(
        "closure_forwarded_cleanup", "cap", "check", "err:E105",
        _RECEIPT + _FORWARD + """run() uint:
 n=4
 apply(|| { r=Receipt{n}; n })
""", must_contain=("function 'run' performs undeclared effect(s): io",), selfhost_strict=True,
    ),
    Case(
        "closure_forwarded_narrow_adapter", "cap", "check", "err:E105",
        _FORWARD + """pure_only(f Fn() uint) uint: f()
relay(g Fn() uint uses io) uint uses ..g: pure_only(|| g())
main() uses io:
 a Fn() uint uses io=work
 _=relay(a)
""", must_contain=("forwarded callback 'g' allows io",),
        must_not_contain_re=r"(?s)error\[E105\].*error\[E105\]", selfhost_strict=True,
    ),
    Case(
        "closure_forwarded_stored_effects", "cap", "check", "err:E105",
        _FORWARD + """ignore(f Fn() uint uses io net) uint uses ..f: 0
relay(g Fn() uint uses io net) uint uses ..g:
 h=|| g()
 values=[h]
 ignore(values[0])+h()
main(): _=relay(pure)
""", must_contain=("function 'relay' performs undeclared effect(s): io net",), selfhost_strict=True,
    ),
    Case(
        "closure_forwarded_unused_callback", "cap", "check", "err:E105",
        _FORWARD + """unused(f Fn() uint uses io net, g Fn() uint uses io net) uint uses ..f ..g: 0
relay(g Fn() uint uses io net) uint uses ..g: unused(pure, || g())
named() uint: unused(work, pure)
typed() uint:
 f Fn() uint uses net=|| 1
 unused(pure, f)
lifted() uint: relay(work)
""", must_contain=("function 'named' performs undeclared effect(s): io",
                   "function 'typed' performs undeclared effect(s): net",
                   "function 'lifted' performs undeclared effect(s): io"), selfhost_strict=True,
    ),
    *[Case("closure_forwarded_" + name, "cap", "check", "err:" + error,
           _FORWARD + body + "\n", selfhost_strict=True,
           must_contain=("method 'R.go' performs effect(s) 'io'",) if name == "interface" else ())
      for name, error, body in (
          ("parameter", "E101", "run(f fn() uint) uint uses ..f: f()"),
          ("ceiling", "E105", "run() uint uses io: narrow(work)\nnarrow(f Fn() uint uses net) uint uses ..f: f()"),
          ("array", "E105", "run(g Fn() uint uses io) uint uses ..g { a=[|| g()]; a[0]() }\nmain(): _=run(work)"),
          ("nested", "E105", "run(g Fn() uint uses io) uint uses ..g { h=|| g(); v,n=(|| h(),1); v()+n }"
           "\nmain(): _=run(work)"),
          ("optional", "E105", "_some<T>(x T) ?T: x\n"
           "run(g Fn() uint uses io) uint uses ..g { h=|| g(); if q=_some(h): return q(); 0 }"
           "\nmain(): _=run(work)"),
          ("independent", "E105", "run(g Fn() uint uses io) uint uses ..g: apply(|| work()+g())"),
          ("address", "E105", "run(g Fn() uint uses io) uint uses ..g { p=&g; *p=work; g() }"),
          ("loop", "E105", "run(g Fn() uint uses io,b bool) uint uses ..g { n=0; while b { n+=g(); g=work }; n }"),
          ("erased", "E105", "run() uint { v Fn(Fn() uint uses io net) uint=apply; v(work) }"),
          ("interface", "E116", "struct R: n uint\nR.go(f Fn() uint uses io) uint uses ..f: f()"
           "\niface I: go(f Fn() uint uses io) uint"
           "\nrun(x *R) uint: call(x)\ncall(x I) uint: x.go(work)"),
      )],
]
