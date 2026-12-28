"""Decode the C11 layouts in cgen_types.qq for both native debuggers."""

import codecs
import json

TYPES = r"^qq(t_(str|bytes)|(sl?|o|e)_[0-9]+|et_[0-9]+_[a-zA-Z0-9_]+)$"
# An interrupted assignment may leave any of these lengths uninitialised.
MAX_BYTES = 1024
MAX_CHILDREN = 256
MAX_SLOTS = 65536
SCALARS = {
    "uint8_t": "byte",
    "uint16_t": "half",
    "uint32_t": "word",
    "uint64_t": "uint",
    "int8_t": "i8",
    "int16_t": "i16",
    "int32_t": "i32",
    "int64_t": "int",
    "float": "f32",
    "double": "f64",
    "_Bool": "bool",
    "bool": "bool",
    "qqt_str": "str",
    "qqt_bytes": "bytes",
}


class Display:
    def __init__(self, summary, count=0, child=None, indexed=False):
        self.summary = summary
        self.count = count
        self.child = child
        self.indexed = indexed


def _text(value, limit=MAX_BYTES):
    length = int(value["len"])
    data = value["ptr"].read(min(length, limit)) if length else b""
    # The C11 backend shares the str type with byte slices. Keep binary data intact.
    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(data, final=length <= limit)
        result = json.dumps(text, ensure_ascii=False)
    except UnicodeDecodeError:
        result = repr(data)
    return result + ("…" if length > limit else "")


def _preview(value):
    if value.type.startswith("qqet_"):
        return _enum_name(value)
    kind = SCALARS.get(value.type)
    if kind in ("str", "bytes"):
        return _text(value, 96)
    if kind == "bool":
        return "true" if int(value) else "false"
    if kind in ("f32", "f64"):
        return value.scalar_text()
    if kind:
        return str(int(value))
    return "…"


def _sequence(ptr, length, cap=None):
    element = SCALARS.get(ptr.element, "…")
    label = f"[]{element}" if cap is None else f"Vec<{element}>"
    if cap is not None and element == "byte":
        # str.Buf and Vec<byte> have identical fields in native debug info.
        label = "Buf/Vec<byte>"
    if (length and not int(ptr)) or (cap is not None and length > cap):
        return Display(f"{label} (invalid length or pointer)")
    count = min(length, MAX_CHILDREN)
    suffix = f", cap {cap}" if cap is not None else ""
    if count < length:
        suffix += f", showing {count}"
    return Display(f"{label} (len {length}{suffix})", count, lambda i: (f"[{i}]", ptr[i]), True)


def _map(value, storage):
    length = int(value["qqm_len"])
    cap = int(value["qqm_cap"])
    ctrl = value["qqm_ctrl"]
    slots = value[storage]
    label = {"qqm_slots": "Map", "qqm_ents": "StrMap", "qqm_kv": "U64Map"}[storage]
    if length > cap or (length and not (int(ctrl) and int(slots))):
        return Display(f"{label} (invalid length or pointer)")
    live = []
    limit = min(length, MAX_CHILDREN)
    if limit:
        # A high control bit marks a live entry. Never read a tombstone.
        for i, tag in enumerate(ctrl.read(min(cap, MAX_SLOTS))):
            if tag & 0x80:
                live.append(i)
                if len(live) == limit:
                    break

    def child(index):
        i = live[index]
        if storage == "qqm_kv":
            key, val = slots[i * 2], slots[i * 2 + 1]
        else:
            slot = slots[i]
            key, val = slot["qqm_key"], slot["qqm_val"]
            if storage == "qqm_slots":
                key, val = key["qqm__val"], val["qqm__val"]
        return f"[{_preview(key)}]", val

    suffix = f", showing {len(live)}" if len(live) < length else ""
    return Display(f"{label} (len {length}, cap {cap}{suffix})", len(live), child)


def _optional(value):
    ok = int(value["ok"])
    if not ok:
        return Display("none")
    if ok != 1:
        return Display(f"invalid optional flag {ok}")
    if "v" not in value.fields():
        return Display("some()")
    payload = value["v"]
    return Display(f"some({_preview(payload)})", 1, lambda i: ("value", payload))


def _enum_name(value):
    # The type and its constants carry the same enum ID. Either name can contain underscores.
    if value.type.startswith("qqet_"):
        enum_id, _, name = value.type[5:].partition("_")
        symbol = value.scalar_text() or ""
        prefix = f"qqev_{enum_id}_"
        if name and symbol.startswith(prefix):
            return f"{name}.{symbol[len(prefix) :]}"
    return f"variant #{int(value)}"


def _enum(value):
    # Unit variants have a tag but no union member. Never show an inactive payload.
    raw = value["tag"]
    tag = int(raw)
    variant = f"v{tag}"
    label = _enum_name(raw)
    if variant not in value.fields():
        return Display(label)
    payload = value[variant]
    fields = [name for name in payload.fields() if name and name.startswith("f")]
    # Zero-sized fields have no storage. Their neighbours retain the original
    # argument positions in both C11 and direct debug info.
    dense = all(name == f"f{i}" for i, name in enumerate(fields))
    preview = []
    for name in fields[:4]:
        text = _preview(payload[name])
        preview.append(text if dense else f"[{name[1:]}]={text}")
    if len(fields) > 4:
        preview.append("…")

    def child(index):
        name = fields[index]
        return f"[{name[1:]}]", payload[name]

    return Display(f"{label}({', '.join(preview)})", len(fields), child, dense)


def display(value):
    if value.type in ("qqt_str", "qqt_bytes"):
        return Display(_text(value))
    if value.type.startswith("qqsl_"):
        return _sequence(value["ptr"], int(value["len"]))
    if value.type.startswith("qqo_"):
        return _optional(value)
    if value.type.startswith("qqet_"):
        return Display(_enum_name(value))
    if value.type.startswith("qqe_"):
        return _enum(value)
    fields = value.fields()
    # Record names are erased. Require the exact storage fields and types
    # before interpreting a record as a standard library container.
    sized = "qqm_len" in fields and "qqm_cap" in fields and value["qqm_len"].type == value["qqm_cap"].type == "uint64_t"
    if sized and fields == ["qqm_ptr", "qqm_len", "qqm_cap"] and value["qqm_ptr"].element:
        return _sequence(value["qqm_ptr"], int(value["qqm_len"]), int(value["qqm_cap"]))
    if (
        sized
        and len(fields) == 8
        and fields[0] == "qqm_ctrl"
        and fields[1] in ("qqm_slots", "qqm_ents", "qqm_kv")
        and fields[2:] == ["qqm_len", "qqm_cap", "qqm_fill", "qqm_seed", "qqm_k1", "qqm_keyed"]
        and value["qqm_ctrl"].element == "uint64_t"
        and value[fields[1]].element
    ):
        return _map(value, fields[1])
    names = [name for name in fields if name and name.startswith("qqm_")]
    summary = ", ".join(name[4:] for name in names[:4])
    if len(names) > 4:
        summary += ", …"
    return Display("{" + summary + "}", len(names), lambda i: (names[i][4:], value[names[i]]))
