"""Map entry zero initialization follows the concrete value type."""
from . import Case

_MAP = "import std/map\n"
_VALUE = "struct Value: n uint\nValue.close(): _=n\n"
_WRAPPER = "@zero_valid\nstruct Wrapper<T>: inner T\nWrapper<T>.close(): _=1\n"
_DECLS = (("approved.qq", _WRAPPER), ("ordinary.qq", _WRAPPER.split("\n", 1)[1]))
_IMPORTS = "import approved as a\nimport ordinary as b\n"


def _entry(value, effects="alloc"):
    return f"f() uses {effects}:\n use m=map.new_fast<uint,{value}>()\n _=m.entry(1)\n"


def _rejected(name, source, reason, category="temporal"):
    return Case(name, category, "check", "err:E133", _MAP + source,
                must_contain=(reason, "Map.get_or_put", "Map.set"), selfhost_strict=True)


CASES = [
    _rejected("audit_map_entry_nonnull", _WRAPPER + _entry("Wrapper<*uint>"), "non-null value"),
    _rejected("audit_map_entry_no_empty_std",
              "import std/sync\n" + _entry("sync.Mutex", "alloc sync mem"), "protected type", "cap"),
    _rejected("audit_map_entry_cleanup", _VALUE + _entry("Value", "alloc mem"), "active cleanup"),
    _rejected("audit_map_entry_nested_cleanup",
              _VALUE + _WRAPPER + _entry("Wrapper<Value[1]>"), "active cleanup"),
    _rejected("audit_map_entry_zero_variant",
              _VALUE + "enum Choice<T>: chosen(value T) absent\n" + _entry("Choice<Value>"),
              "active cleanup"),
    _rejected("audit_map_entry_iface", _VALUE + """iface Entry:
 entry(key uint) *Value uses alloc
f() uses alloc:
 use m=map.new_fast<uint,Value>()
 entry Entry=&m
 _=entry.entry(1)
""", "active cleanup"),
    Case("audit_map_entry_imported_declaration", "temporal", "check", "pass",
         _MAP + _IMPORTS + _entry("a.Wrapper<uint>"), extra_files=_DECLS, selfhost_strict=True),
    Case("audit_map_entry_distinct_declaration", "temporal", "check", "err:E133",
         _MAP + _IMPORTS + _entry("b.Wrapper<uint>"), must_contain=("active cleanup", "Map.get_or_put"),
         extra_files=_DECLS, selfhost_strict=True),
    Case("audit_map_entry_zero_valid", "temporal", "check", "pass", _MAP + _VALUE + _WRAPPER + """
enum Choice<T>: absent chosen(value T)
@zero_valid
enum Status<T>: absent chosen(value T)
Status<T>.close(): _=1
_entry<T>() uses alloc:
 use m=map.new_fast<uint,T>()
 _=m.entry(1)
f() uses alloc:
 _entry<Wrapper<Value[0]>>()
 _entry<Wrapper<?Value>>()
 _entry<Choice<Value>>()
 _entry<Status<uint>>()
 use owned=map.new_fast<uint,Value>()
 owned.set(1,Value{5})
 _=owned.get_or_put(2,Value{7})
""", selfhost_strict=True),
]
