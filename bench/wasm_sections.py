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


def _signed(data, pos, end, bits):
    for shift in range(0, bits, 7):
        if pos == end:
            raise ValueError("truncated Wasm constant")
        byte = data[pos]
        pos += 1
        if byte < 128:
            if shift + 7 > bits:
                limit = 1 << (bits - shift - 1)
                if limit <= byte < 128 - limit:
                    break
            return pos
    raise ValueError("invalid signed Wasm constant")


def _instructions(data, pos, end):
    # Count decoded opcodes in qq's output subset. The final END is an
    # instruction, while a prefix and its subopcode form a single instruction.
    instructions = branches = indirect = depth = 0
    while pos < end:
        op = data[pos]
        pos += 1
        instructions += 1
        if op == 0x0B:
            if depth:
                depth -= 1
            elif pos == end:
                return instructions, branches, indirect
            else:
                raise ValueError("trailing Wasm instructions")
        elif op in (2, 3, 4):
            depth += 1
            _, pos = leb(data, pos, end)
        elif op in (0x0C, 0x0D, 0x0E, 0x10):
            # br_table is one site, however many labels it lists. Direct
            # calls count as branches just as they do on native targets.
            branches += 1
            labels = 0
            if op == 0x0E:
                labels, pos = leb(data, pos, end)
            for _ in range(labels + 1):
                _, pos = leb(data, pos, end)
        elif op == 0x11 or 0x28 <= op <= 0x3E:
            indirect += op == 0x11
            _, pos = leb(data, pos, end)
            _, pos = leb(data, pos, end)
        elif 0x20 <= op <= 0x24:
            _, pos = leb(data, pos, end)
        elif op in (0x3F, 0x40):
            pos += 1
        elif op in (0x41, 0x42):
            pos = _signed(data, pos, end, 32 if op == 0x41 else 64)
        elif op in (0x43, 0x44):
            pos += 4 if op == 0x43 else 8
        elif op == 0xFC:
            sub, pos = leb(data, pos, end)
            if sub in (10, 11):
                pos += 2 if sub == 10 else 1
            elif sub > 7:
                raise ValueError(f"unknown Wasm bulk instruction {sub}")
        elif op == 0xFD:
            sub, pos = leb(data, pos, end)
            if sub in (0, 11):
                _, pos = leb(data, pos, end)
                _, pos = leb(data, pos, end)
            elif sub not in (0x13, 0xE4, 0xE5, 0xE6):
                raise ValueError(f"unknown Wasm SIMD instruction {sub}")
        elif op not in (0, 1, 5, 0x0F, 0x1A, 0x1B) and not 0x45 <= op <= 0xC4:
            raise ValueError(f"unknown Wasm instruction {op:#x}")
    raise ValueError("missing Wasm function end")


def _code(data, start, end):
    bodies, pos = leb(data, start, end)
    instructions = branches = indirect = 0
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
        ops, sites, calls = _instructions(data, pos, stop)
        instructions += ops
        branches += sites
        indirect += calls
        pos = stop
    if pos != end:
        raise ValueError("trailing Wasm code")
    return bodies, instructions, branches, indirect


def count_function_declarations(data, start, end):
    count, pos = leb(data, start, end)
    for _ in range(count):
        _, pos = leb(data, pos, end)
    if pos != end:
        raise ValueError("trailing Wasm function declarations")
    return count


def receipt_counts(data):
    # Repeated import names still occupy separate entries.
    functions = bodies = instructions = branches = imported = indirect = 0
    for section, start, end in sections(data):
        if section == 2:
            imported = sum(1 for _ in _imports(data, start, end))
        elif section == 3:
            functions = count_function_declarations(data, start, end)
        elif section == 10:
            bodies, instructions, branches, indirect = _code(data, start, end)
    if not functions or functions != bodies:
        raise ValueError(f"Wasm declares {functions} functions and defines {bodies} bodies")
    return functions, instructions, branches, imported, indirect
