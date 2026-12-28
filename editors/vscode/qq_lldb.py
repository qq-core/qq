"""Load with LLDB's command script import /path/to/qq_lldb.py."""

import lldb
import qq_debug

_errors = (RuntimeError, ValueError, TypeError, OverflowError)


class _Value:
    def __init__(self, raw):
        self.raw = raw.GetNonSyntheticValue()
        if not self.raw.IsValid() or self.raw.GetError().Fail():
            raise ValueError("unavailable value")
        self.type = self.raw.GetTypeName()

    def __getitem__(self, key):
        if isinstance(key, int):
            # LLDB 18 cannot resolve "[i]" on a pointer. A child at a byte
            # offset keeps the parent path even for pointers to records.
            element = self.raw.GetType().GetPointeeType()
            offset = key * element.GetByteSize()
            if offset > 0xFFFFFFFF:
                # The offset API takes uint32_t even on 64-bit targets.
                base = int(self)
                address = base + offset
                if not base or address >= 1 << (8 * self.raw.GetByteSize()):
                    raise ValueError("invalid element address")
                return _Value(self.raw.CreateValueFromAddress(f"[{key}]", address, element))
            return _Value(self.raw.CreateChildAtOffset(f"[{key}]", offset, element))
        return _Value(self.raw.GetChildMemberWithName(key))

    def __int__(self):
        error = lldb.SBError()
        if self.type in ("int8_t", "int16_t", "int32_t", "int64_t"):
            number = self.raw.GetValueAsSigned(error)
        else:
            number = self.raw.GetValueAsUnsigned(error)
        if error.Fail():
            raise ValueError(str(error))
        return number

    def scalar_text(self):
        return self.raw.GetValue()

    def fields(self):
        return [self.raw.GetChildAtIndex(i).GetName() for i in range(self.raw.GetNumChildren())]

    @property
    def element(self):
        return self.raw.GetType().GetPointeeType().GetName()

    def read(self, length):
        error = lldb.SBError()
        data = self.raw.GetProcess().ReadMemory(int(self), length, error)
        if error.Fail() or len(data) != length:
            raise ValueError(str(error))
        return data


def _display(value):
    try:
        return qq_debug.display(_Value(value))
    except _errors:
        return qq_debug.Display("<unavailable>")


def summary(value, _internal_dict):
    return _display(value).summary


class Children:
    def __init__(self, value, _internal_dict):
        self.value = value
        self.update()

    def update(self):
        self.view = _display(self.value)
        return False

    def num_children(self):
        return self.view.count

    def get_child_index(self, name):
        if self.view.indexed:
            if name.startswith("[") and name.endswith("]") and name[1:-1].isdigit():
                i = int(name[1:-1])
                if i < self.view.count:
                    return i
            return -1
        for i in range(self.view.count):
            try:
                if self.view.child(i)[0] == name:
                    return i
            except _errors:
                continue
        return -1

    def get_child_at_index(self, index):
        if 0 <= index < self.view.count:
            try:
                name, value = self.view.child(index)
                return value.raw.Clone(name)
            except _errors:
                return None


def __lldb_init_module(debugger, _internal_dict):
    opts = f"-w qq -p -x '{qq_debug.TYPES}'"
    debugger.HandleCommand(f"type summary add -v -F {__name__}.summary {opts}")
    debugger.HandleCommand(f"type synthetic add -l {__name__}.Children {opts}")
    debugger.HandleCommand("type category enable qq")
