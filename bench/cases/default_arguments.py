from . import Case, ALL_RT_INTERP_PROFILES


CASES = [
    Case(
        "nested_empty_enum_default", "cap", "check", "err:E133",
        """enum Empty {}
struct Part: value Empty
struct Config: part ?Part
unused(c Config=.{part=Part{}}) uses mem: return
main(): return
""",
        must_contain=("struct literal 'Part' omits required field 'value'",),
        must_not_contain_re=r"error\[E108\]",
        selfhost_strict=True,
    ),
    Case(
        "optional_empty_enum_default", "cap", "check", "pass",
        """enum Empty {}
struct Config: value ?Empty
unused(c Config=Config{}): return
main(): return
""",
        selfhost_strict=True,
    ),
    Case(
        "empty_slice_default", "cap", "run", "pass",
        """import api
count(values []uint=[]) uint: values.len
main():
 data=[3,5]
 assert(count()==0 && count(data)==2)
 assert(api.count<byte>(7)==0 && api.count<uint>(7,values=data)==2)
 assert(api.optional()==0 && api.optional(none)==9)
 assert(api.bytes_len()==0)
""",
        profiles=ALL_RT_INTERP_PROFILES,
        extra_files=(("api.qq", """count<T>(x T,values const []T=[]) uint: values.len
optional(values ?[]word=[]) uint: if items=values: items.len else: 9
bytes_len(values bytes=[]) uint: values.len
"""),),
        selfhost_strict=True,
    ),
    Case(
        "empty_slice_default_rejects_other_arrays", "cap", "check", "err:E108",
        """import std/vec
body() uint: 7
nonempty(values const []uint=[7]): return
unused<T>(x T,values const []T=[body()]): return
owner(values vec.Vec<uint>=[]) uses alloc: return
fixed(values uint[0]=[]): return
""",
        min_count=4,
        must_contain=(":3:30: error[E108]", ":4:32: error[E108]"),
        selfhost_strict=True,
    ),
    Case(
        "nested_typed_record_default", "cap", "run", "pass",
        """import api
MAX_LIMIT=7
main():
 assert(api.limit()==64)
 assert(api.limit_for<byte>(7)==64)
 assert(api.limit(conf=api.Config{budget=api.Budget{window=api.Window{lo=1 hi=5}}})==4)
""",
        extra_files=(("api.qq", """MAX_LIMIT=64
struct Window: lo,hi uint
struct Budget: window Window
struct Config: budget Budget
limit(conf Config=Config{budget=Budget{window=Window{hi=MAX_LIMIT}}}) uint:
 conf.budget.window.hi-conf.budget.window.lo
limit_for<T>(x T,conf Config=Config{Budget{Window{hi=MAX_LIMIT}}}) uint:
 limit(conf)
"""),),
        profiles=ALL_RT_INTERP_PROFILES,
        selfhost_strict=True,
    ),
    Case(
        "nested_typed_record_default_rejects_resources", "cap", "check", "err:E108",
        """struct Leaf: n uint
struct Config: leaf Leaf
next() uint uses io: 7
unused<T>(x T,c Config=Config{leaf=Leaf{n=next()}}): return
struct Slot: addr *uint
struct Slots: slot Slot
pointer(c Slots=Slots{}): return
struct Ticket: id uint
Ticket.close(): return
struct Group: ticket Ticket
owner(c Group=Group{ticket=Ticket{}}): return
""",
        min_count=3,
        must_contain=(":4:24: error[E108]", ":7:17: error[E108]", ":11:15: error[E108]"),
        selfhost_strict=True,
    ),
    Case(
        "optional_record_default", "cap", "run", "pass",
        """struct Limit: count uint
struct Plan: limit ?Limit, fallback ?uint
choose(p Plan=Plan{limit=Limit{count=5}, fallback=none}) uint:
 if l=p.limit: return l.count
 p.fallback ?? 7
select(p ?Limit=Limit{count=9}) uint: if l=p: l.count else: 2
main():
 assert(choose()==5 && choose(Plan{})==7 && choose(Plan{fallback=3})==3)
 assert(select()==9 && select(none)==2)
""",
        profiles=ALL_RT_INTERP_PROFILES,
        selfhost_strict=True,
    ),
    Case(
        "optional_record_default_rejects_resources", "cap", "check", "err:E108",
        """struct Slot: value ?*uint
pointer(s Slot=Slot{value=none}): return
struct Ticket: id uint
Ticket.close(): return
struct Holder: value ?Ticket
owner(s Holder=Holder{value=none}): return
""",
        min_count=2,
        must_contain=(":2:16: error[E108]", ":6:16: error[E108]"),
        selfhost_strict=True,
    ),
    Case(
        "record_default_declaration", "cap", "check", "err:E108",
        """import api
struct Config: n uint
struct Holder: p *uint
struct Ticket: id uint
Ticket.close(): return
next() uint uses io: 7
unused<T>(x T,c Config=Config{n=next()}): return
owned(c Ticket=Ticket{}): return
missing(c Holder=Holder{}): return
hidden(c api.Plan=api.Plan{1,2}): return
bad(c Config=Config{n=true}): return
main():
 missing()
 missing()
 bad(Config{})
""",
        extra_files=(("api.qq", "struct Plan: n uint, _fee uint\n"),),
        min_count=3, allow_extra=("E113", "E116"),
        must_contain=(":7:24: error[E108]", ":8:16: error[E108]", ":9:18: error[E108]",
                      ":10:30: error[E113]", ":11:23: error[E116]"),
        selfhost_strict=True,
    ),
    Case(
        "inferred_record_default", "cap", "run", "pass",
        """import api
LIMIT=9
struct WithTuple: pair (uint,uint)
omitted(w WithTuple=WithTuple{}) uint:
 first,second=w.pair
 first+second
main():
 assert(api.width()==5 && api.width(.{range=.{start=1,end=8}})==7)
 assert(api.empty()==0 && api.generic<byte>(2)==5)
 assert(api.optional()==0 && api.optional(none)==9)
 assert(omitted()==0)
""",
        extra_files=(("api.qq", """LIMIT=7
struct Range: start, end uint
struct Config: range Range
width(c Config=.{range=.{start=2,end=LIMIT}}) uint: c.range.end-c.range.start
empty(c Config=.{}) uint: c.range.end
optional(c ?Config=.{}) uint: if actual=c: empty(actual) else: 9
generic<T>(value T,c Config=Config{range=.{start=2,end=LIMIT}}) uint: width(c)
"""),),
        profiles=ALL_RT_INTERP_PROFILES,
        selfhost_strict=True,
    ),
    Case(
        "inferred_record_default_rejects_resources", "cap", "check", "err:E108",
        """struct Range: start, end uint
next() uint uses io: 7
unused<T>(value T,r Range=.{end=next()}): return
struct Slot: addr *uint
pointer(s Slot=.{}): return
struct Ticket: id uint
Ticket.close(): return
struct Holder: ticket Ticket
owner(h Holder=.{ticket=.{}}): return
""",
        min_count=3,
        must_contain=(":3:27: error[E108]", ":5:16: error[E108]", ":9:16: error[E108]"),
        selfhost_strict=True,
    ),
    Case(
        "inferred_record_default_rejects_applied_generics", "cap", "check", "err:E108",
        """import record_types as ty
struct Boxed<T>: item T
unused_applied<T>(tag T,value ty.Boxed<?(uint,uint)>=.{item=.{2,7}}): return
unused_dependent<T>(tag T,value ?Boxed<T>=.{}): return
struct WithBox: box ?Boxed<uint>
unused_field<T>(tag T,value WithBox=.{box=.{item=7}}): return
unused_named<T>(tag T,value WithBox=WithBox{box=.{item=7}}): return
""",
        extra_files=(("record_types.qq", "struct Boxed<T>: item T\n"),),
        min_count=4,
        must_contain=(":3:54: error[E108]", ":4:43: error[E108]", ":6:37: error[E108]", ":7:37: error[E108]"),
        selfhost_strict=True,
    ),
    Case(
        "inferred_record_default_rejects_tuples", "cap", "check", "err:E108",
        """empty(pair (uint,uint)=.{}): return
positional(pair (uint,uint)=.{2,7}): return
optional(pair ?(uint,uint)=.{}): return
struct Wrapped: pair (uint,uint)
nested(w Wrapped=.{pair=.{2,7}}): return
struct WrappedOpt: pair ?(uint,uint)
nested_opt(w WrappedOpt=.{pair=.{2,7}}): return
unused<T>(tag T, value ?(uint,uint)=.{}): return
unused_nested<T>(tag T, value Wrapped=.{pair=.{2,7}}): return
unused_positional<T>(tag T, value WrappedOpt=WrappedOpt{.{2,7}}): return
""",
        min_count=8,
        must_contain=(
            ":1:24: error[E108]", ":2:29: error[E108]", ":3:28: error[E108]",
            ":5:18: error[E108]", ":7:25: error[E108]", ":8:37: error[E108]",
            ":9:39: error[E108]", ":10:46: error[E108]",
        ),
        selfhost_strict=True,
    ),
    Case(
        "fieldless_enum_record_default", "cap", "run", "pass",
        """import modes
enum Local: closed, active(uint)
Local.close(): return
CHOSEN modes.Mode=modes.Mode.closed
enum Flag<T>: off, on
struct Leaf: mode ?modes.Mode, fallback modes.Mode, flag Flag<byte>
struct Plan: primary modes.Mode, leaf Leaf, enabled bool
choose(p Plan=.{enabled=modes.Mode.active==.active,leaf=.{mode=.active},primary=CHOSEN}) modes.Mode:
 if p.enabled: return p.leaf.mode ?? p.primary
 p.primary
empty(p Plan=Plan{}) modes.Mode: p.leaf.fallback
read_flag(leaf Leaf=.{flag=.on}) Flag<byte>: leaf.flag
check_close(p Plan=.{enabled=modes.Mode.closed.has_close}, local bool=Local.closed.has_close):
 assert(!p.enabled && local)
main():
 check_close()
 assert(choose()==modes.Mode.active && empty()==modes.Mode.closed)
 assert(read_flag()==Flag<byte>.on)
 assert(choose(Plan{primary=modes.Mode.closed})==modes.Mode.closed)
""",
        extra_files=(("modes.qq", "enum Mode: closed, active\n"),),
        profiles=ALL_RT_INTERP_PROFILES,
        selfhost_strict=True,
    ),
    Case(
        "fieldless_enum_record_default_rejects_runtime_and_payloads", "cap", "check", "err:E108",
        """enum Mode: idle, active
struct Plain: mode Mode
next() Mode: .active
unknown(p Plain=Plain{mode=.missing}): return
computed(p Plain=Plain{mode=next()}): return
enum Tagged: idle, active(uint)
struct WithPayload: mode Tagged
payload(p WithPayload=WithPayload{mode=.active(5)}): return
empty(p WithPayload=WithPayload{mode=.idle}): return
enum Closing: idle, active
Closing.close(): return
struct Owns: mode Closing
owner(p Owns=Owns{mode=.active}): return
runtime(b bool=next().has_close): return
""",
        min_count=6,
        must_contain=(":4:17: error[E108]", ":5:18: error[E108]", ":8:23: error[E108]",
                      ":9:21: error[E108]", ":13:14: error[E108]", ":14:16: error[E108]"),
        selfhost_strict=True,
    ),
    Case(
        "invalid_default_diagnostic_named", "cap", "check", "err:E108",
        """f(x str="default") uint!bad: fail bad
take(x uint) uint: x
main() { _=g(y=0)+1; _=take("wrong"); _=f()+1 }
g(x uint=sizeof(f()),y uint=0) uint!bad: x+y
""",
        allow_extra=("E112", "E116"),
        must_contain=(":3:12: error[E112]:", ":3:29: error[E116]:", ":3:41: error[E112]:",
                      ":4:10: error[E108]: default parameter value must be a compile-time constant"),
        must_not_contain_re=(r"(?s):4:\d+: error\[E112\]|"
                             r"default parameter value must be a compile-time constant.*:3:41: error\[E112\]"),
        selfhost_strict=True,
    ),
    Case(
        "invalid_default_effect_origin", "cap", "check", "err:E108",
        """extern getchar() int uses io
extern putchar(c int) int uses io
select(n int=getchar(), keep bool=true) int: n
main():
 _ = select()
 _ = select(keep=false)
 _ = select("wrong", keep=true)
 _ = putchar(65)
""",
        allow_extra=("E105", "E116"),
        must_contain=(":3:14: error[E108]: default parameter value must be a compile-time constant",
                      ":7:13: error[E116]: argument 1 of 'select' expects 'int', got 'str'",
                      ":4:1: error[E105]: function 'main' performs undeclared effect(s): mem io",
                      ":8:6: note: calling extern 'putchar' requires mem"),
        must_not_contain_re=r"note: calling extern 'getchar'",
        selfhost_strict=True,
    ),
    Case(
        "invalid_default_diagnostic_range", "cap", "check", "err:E116",
        """g<T>(a T=-1,b T=0) T: a
take(x bool): _=x
main() { _=g<uint>(b=7); take("bad"); _=plain(); _=g<uint>(1,b=7) }
plain(x byte=-2) byte: x
""",
        must_contain=(":3:31: error[E116]: argument 1 of 'take' expects 'bool', got 'str'",
                      ":4:14: error[E116]: integer literal -2 out of range for 'byte'",
                      ":1:10: error[E116]: integer literal -1 out of range for 'uint'"),
        must_not_contain_re=(r"(?s)out of range for '(?:byte|uint)'.*argument 1 of 'take'|"
                             r"out of range for 'uint'.*out of range for '(?:byte|uint)'|"
                             r"out of range for 'byte'.*out of range for 'byte'"),
        selfhost_strict=True,
    ),
    Case(
        "implicit_generic_receiver_default_requires_const", "cap", "check", "err:E108",
        """struct Box<T>: item T
enum Choice<T>: item(T) empty
compute() uint: 17
Box.inspect(n uint=compute()) uint: n
Choice.inspect(n uint=compute()) uint: n
""",
        min_count=2,
        must_contain=(":4:20: error[E108]:", ":5:23: error[E108]:"),
        selfhost_strict=True,
    ),
    Case(
        "implicit_generic_receiver_default_shadows_type", "cap", "run", "pass",
        """struct T: member (uint,uint)
struct Leaf: n uint
struct Config: member Leaf
struct Box<T>: item T
struct BoxOther<U>: item U
enum Choice<T>: item(T) empty
Box.inspect(value T=.{member=.{n=2}}) T: value
BoxOther<T>.inspect(value T=.{member=.{n=4}}) T: value
Choice.inspect(value T=.{member=.{n=3}}) T: value
main():
 assert(Box<Config>{}.inspect().member.n==2)
 assert(BoxOther<Config>{}.inspect().member.n==4)
 assert(Choice<Config>.empty.inspect().member.n==3)
""",
        profiles=ALL_RT_INTERP_PROFILES,
        selfhost_strict=True,
    ),
    Case(
        "implicit_generic_receiver_default_unknown_receiver", "cap", "check", "err:E100",
        """struct Leaf: n uint
struct Config: leaf Leaf
Missing.inspect<U>(item U,c Config=.{leaf=.{n=7}}) Config: c
main(): return
""",
        must_contain=(":3:1: error[E100]: unknown receiver type 'Missing'",),
        must_not_contain_re=r"error\[E108\]",
        selfhost_strict=True,
    ),
]
