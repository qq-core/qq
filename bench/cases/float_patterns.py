"""Float match patterns must be checked before lowering."""

from . import ALL_RT_INTERP_PROFILES, Case

_REPAIR = "Use 'if value == other:' to compare floats"


CASES = [
    Case("match_float_constant_values", "arith", "check", "err:E116", """import values
const SINGLE f32 = 1.5
const DOUBLE = 2.5
const INTEGER = 1

single(x f32) uint:
 match x:
  SINGLE: 1
  _: 0

double(x f64) uint:
 match x:
  DOUBLE | INTEGER: 1
  _: 0

integer(x uint) uint:
 match x:
  values.FRACTION: 1
  _: 0
""", extra_files=(("values.qq", "const FRACTION f64 = 1.5\n"),),
         # DOUBLE and INTEGER share the source position of their match arm.
         min_count=4, repeat_error_at="13:3", must_contain=(_REPAIR,), selfhost_strict=True),
    Case("match_float_literal_values", "arith", "check", "err:E116", """pick(x f64) uint:
 match x:
  -1: 1
  'a': 2
  "z": 3
  _: 0
""", min_count=3, must_contain=(_REPAIR,), selfhost_strict=True),
    Case("match_float_wildcard_and_if", "arith", "run", "pass", """const FRACTION f64 = 1.5
const SINGLE f32 = 2.5
pick(x f64) uint: if x == FRACTION: 7 else: 0
same(x f32) bool: x == SINGLE
wild(x f32) uint:
 match x:
  _: 9
main():
 assert(pick(1.5) == 7 && pick(1.0) == 0)
 assert(same(2.5) && !same(3.0))
 assert(wild(1.5) == 9)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True),
]
