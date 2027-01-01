# SPDX-License-Identifier: Apache-2.0
"""Payloads the offline reader can unwrap from public SDK signatures."""

SCALARS = set("uint int usize isize bool byte word half f64 f32 i8 i16 i32 i64 u8 u16 u32 u64".split())


def plain_records(module):
    # Go copies the payload. An opaque field or a close method could require cleanup.
    closing = {f["name"][:-6] for f in module.get("fns", []) if f["name"].endswith(".close")}
    return {t["name"] for t in module.get("structs", [])
            if t["name"] not in closing and not t.get("type_params") and t.get("fields")
            and all(f["ty"] == "str" or f["ty"] in SCALARS for f in t["fields"])}


def payloads(module, functions):
    plain = plain_records(module)
    options = {}
    for fn, result in functions:
        key = fn["name"]
        if key in options or fn.get("errs") or fn.get("type_params"):
            options[key] = None
            continue
        ret = fn.get("ret", "")
        payload = ret[1:] if ret.startswith("?") else ""
        kind = None
        if payload in SCALARS:
            kind = "SCALAR"
        elif payload == "str":
            kind = "TEXT"
        elif result == ret and payload in plain:
            kind = ret
        options[key] = (fn, kind) if kind else None
    for key, option in options.items():
        if option is None:
            continue
        fn, kind = option
        owner, _, name = key.rpartition(".")
        params = fn.get("params", [])
        required = sum("default" not in p for p in params)
        for count in range(required, len(params) + 1):
            yield owner, name, count, kind


def code(mod, kind, types):
    if not kind.startswith("?"):
        return kind
    key = types[mod, kind[1:]]
    if key + 4 > 255:
        raise ValueError("Reader option receiver needs a wider key")
    return f"RECEIVER_BASE+{key}"
