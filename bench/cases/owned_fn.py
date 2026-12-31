"""Cases where erasure must preserve the concrete closure's safety contract."""

from . import ALL_RT_INTERP_PROFILES, Case


def _check(name, code, source, *details):
    return Case("owned_fn_" + name, "temporal", "check", "err:" + code if code else "pass",
                source, must_contain=details, selfhost_strict=True)


def _late_cleanup(name, helper, close, code, message):
    return _check("late_cleanup_" + name, code, f"""{helper}
struct Holder<T>: value T
Holder<T>.close(): {close}
make() (OwnedFn() uint) uses alloc:
 h=Holder<uint>{{7}}
 move|| {{h.value}}
""", message)


_DROP = """mut g=0
struct Mark<T>: x T
Mark<T>.close() uses state: g+=1
"""
_LEAK = """mut saved ?*uint=none
"""

_FACTORY = _DROP + """make() (OwnedFn(uint) uint uses state) uses alloc:
 m=Mark<uint>{1}
 move |x| { m.x+x }
"""


def _invalidated(name, body, prefix=""):
    return _check(name, "E130", _FACTORY + prefix + "bad() uses alloc state:\n" + body + "\n _=*p\n",
                  "invalidated by mutation of 'g'")


def _wide_factory(output):
    # Receiver bit zero and the final argument must remain distinct past the summary mask.
    types = ["uint"] * 63 + ["*?*uint" if output else "uint"]
    args = ",".join(f"x{i}" for i in range(len(types)))
    body = "*x63=&k" if output else "_=k"
    return f"make() (OwnedFn({','.join(types)})) uses alloc:\n k=1\n move |{args}| {{ {body} }}\n"


CASES = [
    _check("const_invocation", "E114", """read(f const *OwnedFn() uint) uint uses alloc: (*f)()
make() (OwnedFn() uint) uses alloc: move || { 7 }
""", "cannot call mutating method 'closure'"),
    _check("unpacked_global", "E122", """bad(f OwnedFn(*uint) uses state) uses alloc state:
 n=7
 f(&n)
"""),
    _check("unpacked_output", "E122", """bad(f OwnedFn(*?*uint,*uint),out *?*uint) uses alloc:
 n=7
 f(out,&n)
"""),
    _check("unpacked_result", "", """read(f OwnedFn(*uint) *uint,p *uint) *uint uses alloc: f(p)
copy(f OwnedFn(*?*uint,*uint),out *?*uint,p *uint) uses alloc: f(out,p)
detach(f OwnedFn() *uint) *uint uses alloc:
 p=f()
 _=f
 p
"""),
    _check("environment_callback", "E122", """make() (OwnedFn(Fn(*uint))) uses alloc:
 n=1
 move |g| { g(&n) }
other():
 g Fn(*uint)=|p| { *p+=1 }
""", "OwnedFn invocation cannot store or return"),
    _check("environment_forwarded", "E122", """pass(g Fn(const *uint),p const *uint): g(p)
make() (OwnedFn(Fn(const *uint))) uses alloc:
 n=1
 move |g| { pass(g,&n) }
other():
 g Fn(const *uint)=|p| { _=*p }
""", "OwnedFn invocation cannot store or return"),
    _check("environment_local", "", """pass(g Fn(*uint),p *uint): g(p)
make() (OwnedFn()) uses alloc:
 n=1
 move || { pass(|p| { *p+=1 },&n) }
"""),
    _check("wide_scalar", "", _wide_factory(False)),
    _check("wide_output", "E122", _wide_factory(True), "OwnedFn invocation cannot store or return"),
    Case(
        "owned_fn_typed_values", "temporal", "run", "pass",
        """struct Row: a,b,c uint
enum Pick: Empty, Full(Row)
struct Mark: n uint
mut count uint
Mark.close() uses state: count+=n

apply<T>(x T,f OwnedFn() T) T uses alloc: f()

tail(s str) str uses alloc:
 f OwnedFn(str) str=move |x| { x[1..] }
 f(s)

main() uses alloc state panic:
 read OwnedFn() byte=move || { 7 }
 missing OwnedFn() ?uint=move || { none }
 assert(apply(read(),move || { 8 })==8 && (missing() ?? 3)==3)
 bias=5
 add OwnedFn(Row) Pick=move |r| { Pick.Full(Row{r.c+bias,r.a,r.b}) }
 unwrap OwnedFn(Pick) Row=move |p| { match p { .Full(x): x, .Empty: Row{} } }
 r=unwrap(add(Row{2,3,4}))
 assert(r.a==9 && r.b==2 && r.c==3)
 n=1
 bump OwnedFn(*uint,str)=move |p,s| { *p+=s.len }
 bump(&n,tail("xyz"))
 assert(n==3)
 take OwnedFn(Mark) Mark uses state=move |m| { m }
 m=take(Mark{5})
 assert(m.n==5 && count==0)
 m.close()
 eat OwnedFn(Mark) uses state=move |x| { _=x.n }
 eat(Mark{3})
 assert(count==8)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "owned_fn_payload_inference", "temporal", "run", "pass",
        """struct Detail: code int
apply<T,E>(x T,f OwnedFn(T) T!bad(E)) T!bad(E) uses alloc: f(x)?
recover<E>(cb OwnedFn(int)!bad(E)) int uses alloc:
 cb(-12) !bad(v): return v.code
 0
main() uses alloc panic:
 n=apply(-11 as int,move |x| { pay(x)? }) !bad(e): e.code
 assert(n==11)
 assert(recover(move |x| { check(x)? })==12)
 m=apply(4 as int,move |x int| { pay(x)? }) !bad: 0
 assert(m==5)
pay(x int) int!bad(Detail):
 check(x)?
 x+1
check(x int)!:
 if x<0: fail bad(Detail{-x})
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    _check("result_range", "E116", """bad() uses alloc:
 f OwnedFn() byte=move || { 256 }
""", "out of range for 'byte'"),
    _check("caller_storage", "", """tail(s []uint) []uint uses alloc:
 f OwnedFn([]uint) []uint=move |p| { p[1..] }
 f(s)
save(out *?*uint,p *uint) uses alloc:
 f OwnedFn(*?*uint,*uint)=move |dst,v| { *dst=v }
 f(out,p)
"""),
    _check("local_output", "E122", """bad(out *?*uint) uses alloc:
 f OwnedFn(*?*uint,*uint)=move |dst,v| { *dst=v }
 n=3
 f(out,&n)
"""),
    _check("environment_result", "E122", """make() (OwnedFn() *uint) uses alloc:
 n=1
 move || { &n }
""", "OwnedFn invocation cannot store or return"),
    _check("environment_output", "E122", """make() (OwnedFn(*?*uint)) uses alloc:
 n=1
 move |out| { *out=&n }
""", "OwnedFn invocation cannot store or return"),
    _check("borrowed_argument", "E122", """bad() *uint uses alloc:
 f OwnedFn(*uint) *uint=move |x| { x }
 n=1
 f(&n)
""", "returned value refers to local"),
    _check("moved_argument", "E123", """struct Mark: n uint
Mark.close(): n=0
bad() uses alloc:
 f OwnedFn(Mark) Mark=move |m| { m }
 m=Mark{5}
 _=f(m)
 _=m.n
""", "use of moved owning value 'm'"),
    _check("void_parameter", "E116", "bad(f OwnedFn(void)): _=0\n", "OwnedFn parameters must have a value type"),
    _check("fallible_conversion", "E116", """take<T>(f OwnedFn(T) T,x T) T uses alloc: f(x)
bad() uint uses alloc:
 f=move |x uint| { if x==0: fail stop else: x }
 take(f,0)
""", "fallible move"),
    _check("unhandled_error", "E112", """bad():
 f=move || { fail stop }
 defer f()
""", "stop"),
    _check("scalar_move", "E123", """bad() uses alloc:
 f OwnedFn() uint=move || { 1 }
 g=f
 _=g()
 _=f()
""", "moved owning value 'f'"),
    _check("capture_view", "E122", """bad() uses alloc:
 s="borrowed"
 f OwnedFn() uint=move || { s.len }
""", "cannot capture borrowed"),
    Case(
        "owned_fn_channel_view_element", "temporal", "check", "err:E122",
        """import std/sync
probe() uses alloc sync:
 ch=sync.chan<*uint>(4)
 f=move || { ch.len_approx() }
 _=f()
""", must_contain=("cannot capture borrowed or arena-backed value 'ch'",),
        allow_extra=("E134",), selfhost_strict=True,
    ),
    _check("channel_user_type", "E122", """struct Chan<T>: p ?*T
probe() uses alloc:
 ch=Chan<uint>{none}
 f=move || { ch.p }
 _=f()
""", "cannot capture borrowed or arena-backed value 'ch'"),
    _check("channel_consumed_capture", "E123", """import std/sync
consume(ch sync.Chan<uint>) uint uses alloc sync: ch.len_approx()
probe() uses alloc sync:
 ch=sync.chan<uint>(4)
 f=move || { consume(ch) }
 _=f()
""", "cannot move owning field out of struct"),
    _check("channel_send_cleanup", "E134", """import std/par
import std/sync
mut seen=0
struct Mark: n uint
Mark.close() uses state: seen+=n
probe() uses alloc sync state:
 ch=sync.chan<Mark>(4)
 t=par.spawn(move || { ch.len_approx() }) !thread: return
 _=t.join()
""", "has a 'close()' method with 'uses state'"),
    _check("capture_uninit", "E122", """import std/mem
bad() uses alloc:
 slot=mem.uninit<OwnedFn() uint>()
 f OwnedFn()=move || { _=&slot }
"""),
    _check("scoped", "E116", """bad(f Fn(uint) uint) (OwnedFn(uint) uint) uses alloc: f
""", "OwnedFn(uint) uint"),
    _check("effect_mismatch", "E116", """bad(f OwnedFn() uint) (OwnedFn() uint uses state): f
""", "OwnedFn() uint uses state"),
    _check("missing_initializer", "E133", """struct Job: task OwnedFn() uint
bad() uses alloc:
 j=Job{}
 _=j.task()
""", "non-null field 'task'"),
    _check("thread", "E134", """import std/par
bad() uses alloc sync:
 f OwnedFn() uint=move || { 1 }
 _=par.spawn(f) !_: return
""", "OwnedFn() uint"),
    _check("reserve_alias", "E132", """take(f OwnedFn(uint) uint) uint uses alloc: 1
bad() uses alloc:
 f OwnedFn(uint) uint=move |x| { x }
 p=&f
 _=(*p)(1+take(f))
""", "needed for a closure call"),
    _check("reserve_index", "E132", """import std/vec
take(jobs Vec<OwnedFn(uint) uint>) uint uses alloc: 1
bad() uses alloc:
 jobs=vec.new<OwnedFn(uint) uint>()
 jobs.push(move |x| { x })
 _=jobs[0](take(jobs))
""", "needed for a closure call"),
    _check("pack_effect", "E105", """bad() (OwnedFn() uint): move || { 1 }
""", "undeclared effect(s): alloc"),
    _check("invoke_inferred_cleanup", "E105", _DROP + """bad() (OwnedFn() uint) uses alloc:
 move || { m=Mark<uint>{3}; m.x }
""", "OwnedFn invocation performs undeclared effect(s): state (permits no enforced effects)",
        ":5:12: note: implicit cleanup calling 'Mark.close' requires state"),
    _check("factory_cleanup", "E105", _DROP + """bad() (OwnedFn() uint) uses alloc:
 m=Mark<uint>{3}
 move || { m.x }
""", "OwnedFn cleanup performs undeclared effect(s): state (permits only alloc)",
        ":3:1: note: calling 'Mark.close' requires state"),
    _late_cleanup("effects", """mut total uint=0
_cleanup<T>(value T):
 total+=uint(value)
 print_u(total)
""", "_cleanup(value)", "E105", "OwnedFn cleanup performs undeclared effect(s): io state"),
    _late_cleanup("return", "_value<T>(value T): uint(value)\n", "_value(value)", "E116",
                  "automatic cleanup requires 'close()' to return void"),
    _late_cleanup("error", """_try_cleanup<T>(value T):
 if uint(value)==0: fail stop
""", "_try_cleanup(value)?", "E116", "automatic cleanup requires an infallible 'close()'"),
    _check("invoke_retention", "E122", _LEAK + """bad() (OwnedFn() uses state) uses alloc:
 x=1
 move || { saved=&x }
""", "OwnedFn invocation cannot store"),
    _check("cleanup_retention", "E122", _LEAK + """struct Mark: n uint
Mark.close() uses state: saved=&n
bad() (OwnedFn() uint uses state) uses alloc:
 m=Mark{1}
 move || { m.n }
""", "OwnedFn cleanup cannot store"),
    _invalidated("discard_global_drop", " p=&g\n _=make()"),
    _invalidated("temporary_global_drop", " p=&g\n _=make()(1)"),
    _invalidated("replacement_global_drop", " f=make()\n p=&g\n f=make()"),
    _invalidated("field_global_drop", " v=Job{make()}\n p=&g\n v.f=make()",
                 "struct Job: f OwnedFn(uint) uint uses state\n"),
    _invalidated("unpack_global_drop", " p=&g\n _,n=(make(),1)"),
    _invalidated("scalar_projection", " p=&g\n _=Mark<uint>{1}.x"),
    _check("pending_global_drop", "E130", _FACTORY + """decline() uint!stop: fail stop
bad() void!stop uses alloc state:
 p=&g
 defer: _=*p
 _=[make(),make()][0](decline()?)
 p=&g
""", "invalidated by mutation of 'g'"),
    _check("array_display", "E116", "bad(x: [2]OwnedFn() uint) uint: x\n", "[2]OwnedFn() uint"),
    _check("nested_array_display", "E116", "bad(x: [3][2]OwnedFn(uint) uint uses state) uint: x\n", "[3][2]OwnedFn(uint) uint uses state"),
    _check("index_exit_drop", "E130", _FACTORY + """decline() uint!stop: fail stop
bad() void!stop uses alloc state:
 p=&g
 defer: _=*p
 _=[[make(),make()]][0][decline()?](0)
 p=&g
""", "invalidated by mutation of 'g'"),
    _check("producer_failure_before_receiver", "", _FACTORY + """struct Job: f OwnedFn(uint) uint uses state
fail_jobs() Job[2]!stop uses alloc: fail stop
good() void!stop uses alloc state:
 p=&g
 defer: _=*p
 _=(fail_jobs()?)[0].f(0)
 p=&g
"""),
    _check("borrowed_receiver_cleanup", "E123", """struct Owner: n uint
Owner.close(): n=0
struct Job: f OwnedFn() uint, p *Owner
Job.close() uses alloc: p.close()
bad() uses alloc:
 o=Owner{1}
 _=Job{f=move || { 1 },p=&o}.f()
 _=o.n
""", "cleanup may also close borrowed owner 'o'"),
    _check("borrowed_index_cleanup", "E123", """struct Owner: n uint
Owner.close(): n=0
struct Job: f OwnedFn() uint, p *Owner
Job.close() uses alloc: p.close()
decline() uint!stop: fail stop
bad() void!stop uses alloc:
 o=Owner{1}
 _=[Job{f=move || { 1 },p=&o}][decline()?].f()
""", "cleanup may also close borrowed owner 'o'"),
    _check("consume_branch", "E123", _FACTORY + """bad(b bool) uses alloc state:
 f=make()
 _=(if b: f else: make())(3)
 _=f(2)
""", "moved owning value 'f'"),
    _check("forward_live", "", _FACTORY + """forward(f OwnedFn(uint) uint uses state) (OwnedFn(uint) uint uses state): f
good() uses alloc state:
 p=&g
 f=forward(make())
 _=f(*p)
 _=*p
"""),
    _check("callback_close_capture", "E123", _DROP + """end(n uint,p *Mark<uint>) uint uses state { p.close(); n }
bad() uses alloc state:
 m=Mark<uint>{3}
 f=move |k Fn(uint,*Mark<uint>) uint uses state| { k(1,&m) }
 _=f(end)
""", "cannot close a captured owner"),
    _check("callback_retain_capture", "E122", _DROP + """mut saved ?const *Mark<uint>=none
save(p const *Mark<uint>) uint uses state { saved=p; p.x }
bad() uses alloc state:
 m=Mark<uint>{3}
 f=move |k fn(const *Mark<uint>) uint| { k(&m) }
 _=f(save)
""", "may store a reference to the local receiver"),
    _check("parameter_drop", "E130", _DROP + """consume(f OwnedFn() uses state) uses alloc state: _=0
bad() uses alloc state:
 m=Mark<uint>{3}
 f OwnedFn() uses state=move || { _=m.x }
 p=&g
 consume(f)
 _=*p
""", "invalidated by mutation of 'g'"),
    _check("separate_dispatch", "", _DROP + """good() uses alloc state:
 m=Mark<uint>{3}
 f OwnedFn() uses state=move || { _=m.x }
 p=&g
 f()
 _=*p
"""),
]
