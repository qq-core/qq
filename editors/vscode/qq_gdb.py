"""Load with GDB's source command or -iex 'source /path/to/qq_gdb.py'."""

import importlib.util
import os
import re

import gdb
import gdb.printing

# GDB's source command does not add the script directory to sys.path.
_spec = importlib.util.spec_from_file_location("qq_debug", os.path.join(os.path.dirname(__file__), "qq_debug.py"))
_qq = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_qq)
_errors = (gdb.error, RuntimeError, TypeError, ValueError, OverflowError)


class _Value:
    def __init__(self, raw):
        self.raw = raw
        self.type = raw.type.unqualified().name or raw.type.tag or ""

    def __getitem__(self, key):
        return _Value(self.raw[key])

    def __int__(self):
        return int(self.raw)

    def scalar_text(self):
        if self.type in ("float", "double"):
            return str(float(self.raw))
        return self.raw.format_string(raw=True)

    def fields(self):
        return [field.name for field in self.raw.type.strip_typedefs().fields()]

    @property
    def element(self):
        typ = self.raw.type
        if typ.code == gdb.TYPE_CODE_PTR:
            return typ.target().unqualified().name or "…"

    def read(self, length):
        return bytes(gdb.selected_inferior().read_memory(int(self), length))


class _Summary(getattr(gdb, "ValuePrinter", object)):
    def __init__(self, view):
        self._view = view

    def to_string(self):
        return self._view.summary


class _Children(_Summary):
    def display_hint(self):
        return "array" if self._view.indexed else None

    def num_children(self):
        return self._view.count

    def child(self, index):
        try:
            name, value = self._view.child(index)
            return name, value.raw
        except _errors:
            return f"[{index}]", "<unavailable>"

    def children(self):
        for i in range(self.num_children()):
            yield self.child(i)


class _QQ(gdb.printing.PrettyPrinter):
    def __call__(self, raw):
        value = _Value(raw)
        if not re.fullmatch(_qq.TYPES, value.type):
            return None
        try:
            view = _qq.display(value)
        except _errors:
            view = _qq.Display("<unavailable>")
        return _Children(view) if view.count else _Summary(view)


gdb.printing.register_pretty_printer(None, _QQ("qq"), replace=True)
