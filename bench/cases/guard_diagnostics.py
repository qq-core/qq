"""Writer attribution for mutations reached through guard views."""

from . import Case


_CHOICE = """import std/par
import std/vec
struct Data: nums vec.Vec<uint>
read(a,b const *par.SharedLock<Data>, first bool) uint uses sync:
{setup} use ga={one}.lock()
 use gb={two}.lock()
 p={view}
 q=if first: ga.as_mut() else: {alternative}.as_mut()
 if n=q.nums.at_mut(0): *n=7
 if n=p.nums.at_mut(0): return *n
 0
"""
_HINT = "finish using the view before writing through or closing the guard"


def _case(name, source, writer, hint=False):
    expected = (f"use of 'p' invalidated by mutation of '{writer}'",)
    return Case(f"guard_nested_{name}", "temporal", "check", "err:E130", source,
                must_contain=expected + ((_HINT,) if hint else ()),
                must_not_contain_re=None if hint else _HINT, selfhost_strict=True)


def _choice(name, writer, *, setup="", one="a", two="a", view="ga.as_mut()", alternative="gb", hint=False):
    source = _CHOICE.format(setup=setup, one=one, two=two, view=view, alternative=alternative)
    return _case(name, source, writer, hint)


CASES = [
    _case("mutation", """import std/par
import std/vec
struct Data: nums vec.Vec<uint>
read(lock const *par.SharedLock<Data>) uint uses sync:
 a=0
 _=a
 b=1
 _=b
 c=2
 _=c
 use guard=lock.lock()
 p=guard.as_mut()
 if n=p.nums.at_mut(0): *n=7
 if n=p.nums.at_mut(0): return *n
 0
""", "guard", True),
    _choice("same_lock", "a", view="gb.as_mut()"),
    _choice("same_alias", "n", setup=" alias=a\n", one="alias", two="alias"),
    _choice("mixed_alias", "n", setup=" alias=a\n", two="alias", view="gb.as_mut()"),
    _choice("alias_chain", "n", setup=" alias=a\n leaf=alias\n", one="leaf", two="alias"),
    _choice("different_locks", "ga", setup=" alias=a\n", one="alias", two="b", hint=True),
    _choice("duplicate_guard", "ga", setup=" alias=a\n", one="alias", two="b", alternative="ga", hint=True),
    _choice("conditional_alias", "n", setup=" alias=if first: a else: b\n", one="alias", two="alias"),
    _choice("conditional_view", "n", setup=" alias=a\n", one="alias", two="b",
            view="if first: ga.as_mut() else: gb.as_mut()"),
]
