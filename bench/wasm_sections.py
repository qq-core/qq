"""Read compiler-emitted Wasm sections for the runtime and receipt tests."""


def leb(data, pos, end=None):
    """Read an unsigned 32-bit field without crossing its enclosing record."""
    limit = len(data) if end is None else end
    value = 0
    for shift in range(0, 35, 7):
        if pos >= limit:
            raise ValueError("truncated Wasm integer")
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128 and value < 1 << 32:
            return value, pos
    raise ValueError("invalid Wasm u32")


def name(data, pos, end=None):
    size, pos = leb(data, pos, end)
    if pos + size > (len(data) if end is None else end):
        raise ValueError("truncated Wasm name")
    return data[pos:pos + size].decode(), pos + size


def sections(data):
    if data[:8] != b"\0asm\1\0\0\0":
        raise ValueError("invalid Wasm header")
    pos = 8
    seen = set()
    while pos < len(data):
        section = data[pos]
        if section and section in seen:
            raise ValueError(f"duplicate Wasm section {section}")
        seen.add(section)
        size, start = leb(data, pos + 1)
        pos = start + size
        if pos > len(data):
            raise ValueError("truncated Wasm section")
        yield section, start, pos


def _imports(data, start, end):
    count, pos = leb(data, start, end)
    for _ in range(count):
        namespace, pos = name(data, pos, end)
        symbol, pos = name(data, pos, end)
        if pos == end:
            raise ValueError("missing Wasm import kind")
        kind = data[pos]
        pos += 1
        if kind == 0:
            _, pos = leb(data, pos, end)  # Function type index.
        elif kind == 2 and pos < end and data[pos] in (0, 1):
            # MIR can import host memory with a minimum and optional maximum.
            limits = 1 + data[pos]
            pos += 1
            for _ in range(limits):
                _, pos = leb(data, pos, end)
        else:
            raise ValueError(f"unexpected Wasm import kind {kind}")
        yield namespace, symbol, kind
    if pos != end:
        raise ValueError("trailing Wasm imports")


def imports(data, module="wasi_snapshot_preview1"):
    result = set()
    for section, start, end in sections(data):
        if section == 2:
            for namespace, symbol, kind in _imports(data, start, end):
                if kind != 0 or namespace != module:
                    raise ValueError(f"unexpected Wasm import {namespace}.{symbol} of kind {kind}")
                result.add(symbol)
    return result


def export_kinds(data):
    result = {}
    for section, start, end in sections(data):
        if section != 7:
            continue
        size, pos = leb(data, start, end)
        for _ in range(size):
            symbol, pos = name(data, pos, end)
            if pos == end:
                raise ValueError("missing Wasm export kind")
            kind = data[pos]
            _, pos = leb(data, pos + 1, end)
            if symbol in result:
                raise ValueError(f"duplicate Wasm export {symbol!r}")
            result[symbol] = kind
        if pos != end:
            raise ValueError("trailing Wasm exports")
    return result


def _code(data, start, end):
    bodies, pos = leb(data, start, end)
    size = 0
    for _ in range(bodies):
        length, pos = leb(data, pos, end)
        stop = pos + length
        if stop > end:
            raise ValueError("Wasm body extends past the code section")
        groups, pos = leb(data, pos, stop)
        for _ in range(groups):
            _, pos = leb(data, pos, stop)
            pos += 1  # One value type per group, regardless of the number of locals.
        if pos >= stop or data[stop - 1] != 0x0b:
            raise ValueError("invalid Wasm body boundary")
        size += stop - pos
        pos = stop
    if pos != end:
        raise ValueError("trailing Wasm code")
    return bodies, size


def count_function_declarations(data, start, end):
    count, pos = leb(data, start, end)
    for _ in range(count):
        _, pos = leb(data, pos, end)
    if pos != end:
        raise ValueError("trailing Wasm function declarations")
    return count


def receipt_counts(data):
    # Count defined functions, instruction bytes including END and all import
    # entries. Repeated import names still occupy separate entries.
    functions = bodies = size = imported = 0
    for section, start, end in sections(data):
        if section == 2:
            imported = sum(1 for _ in _imports(data, start, end))
        elif section == 3:
            functions = count_function_declarations(data, start, end)
        elif section == 10:
            bodies, size = _code(data, start, end)
    if not functions or functions != bodies:
        raise ValueError(f"Wasm declares {functions} functions and defines {bodies} bodies")
    return functions, size, 0, imported, 0
