"""Generate simple and full default case mappings and folds from Unicode 17.0.0."""

from unicode_data import arguments, array, emit, records, unique


def mappings(simple, full):
    assert full.keys().isdisjoint(range(128))
    result = {}
    for cp in sorted((simple.keys() | full.keys()) - set(range(128))):
        target = simple.get(cp, cp)
        assert cp >> 16 == target >> 16
        seq = full.get(cp, ())
        assert cp not in full or 2 <= len(seq) <= 3 and all(0 < c <= 0x10ffff for c in seq)
        result[cp] = ((target - cp) & 0xffff, sum(c << (21 * j) for j, c in enumerate(seq)))
    return result


def trie(pages, tables):
    # Lowercase and folding share most mappings. Both fit in the same one-byte index.
    cells = [table.get((p << 8) + i, (0, 0)) for _, table in tables for p in pages for i in range(256)]
    # Identity is code zero. Only the last codes have expansions.
    ops = sorted(set(cells), key=lambda op: (op[1], op[0]))
    codes = {op: i for i, op in enumerate(ops)}
    assert len(ops) <= 256 and codes[0, 0] == 0
    blocks, leaves = unique([codes[op] for op in cells], 8)
    assert max(blocks) <= 255
    width = 32 * len(pages)
    text = ""
    for i, (name, _) in enumerate(tables):
        text += array(name, "byte", blocks[i * width:(i + 1) * width])
    prefix = tables[0][0]
    text += array(prefix + "_LEAF", "byte", leaves)
    text += array(prefix + "_DELTA", "u16", [delta for delta, _ in ops])
    expansions = [full for _, full in ops if full]
    text += array(prefix + "_FULL", "uint", expansions)
    return text, len(blocks) + len(leaves) + 2 * len(ops) + 8 * len(expansions)


def main():
    args = arguments(__doc__)
    lower, upper = {}, {}
    for cp, _, fields in records(args.ucd, "UnicodeData"):
        if fields[11]:
            upper[cp] = int(fields[11], 16)
        if fields[12]:
            lower[cp] = int(fields[12], 16)
    low_full, up_full = {}, {}
    for cp, _, fields in records(args.ucd, "SpecialCasing"):
        if fields[3]:  # Final_Sigma needs context. The other conditions are locale-specific.
            continue
        for dest, simple, column in ((low_full, lower, 0), (up_full, upper, 2)):
            seq = tuple(int(x, 16) for x in fields[column].split())
            if seq != (simple.get(cp, cp),):
                dest[cp] = seq

    folded, fold_full = {}, {}
    for cp, _, fields in records(args.ucd, "CaseFolding"):
        status, mapping = fields[:2]
        if status == "C":
            folded[cp] = int(mapping, 16)
        elif status == "F":
            fold_full[cp] = tuple(int(x, 16) for x in mapping.split())

    lo = mappings(lower, low_full)
    hi = mappings(upper, up_full)
    fold = mappings(folded, fold_full)
    pages = sorted({cp >> 8 for cp in lo.keys() | hi.keys() | fold.keys()})
    index = bytearray(pages[-1] + 1)
    for i, page in enumerate(pages, 1):
        index[page] = i
    body = array("_PAGES", "byte", index)
    size = len(index)
    ascii_lower = [lower.get(cp, cp) for cp in range(128)]
    ascii_upper = [upper.get(cp, cp) for cp in range(128)]
    assert ascii_lower == [folded.get(cp, cp) for cp in range(128)]
    body += array("_ASCII_LOWER", "byte", ascii_lower) + array("_ASCII_UPPER", "byte", ascii_upper)
    size += len(ascii_lower) + len(ascii_upper)
    for tables in [(("_LOWER", lo), ("_FOLD", fold)), (("_UPPER", hi),)]:
        text, count = trie(pages, tables)
        body += text
        size += count
    body += """
// Each populated page has 32 blocks of eight mapping codes. Code zero leaves the scalar unchanged.
_page(cp uint) uint:
 page=cp>>8
 if page>=_PAGES.len: return 0
 _PAGES[page] as uint

_code(cp,page uint,blocks,leaves const []byte) uint:
 block=blocks[((page-1)<<5)|((cp>>3)&31)] as uint
 leaves[(block<<3)|(cp&7)] as uint

// Simple mappings stay on the same plane. Only the low 16 bits can change.
_simple(cp uint,delta u16) uint: (cp&~0xffff)|((cp+(delta as uint))&0xffff)

// The last codes expand to two or three 21-bit scalars, starting in the low bits.
_full(cp,code uint,deltas const []u16,expansions const []uint) uint:
 first=deltas.len-expansions.len
 if code>=first: return expansions[code-first]
 _simple(cp,deltas[code])

_ascii_lower(cp u32) u32: _ASCII_LOWER[cp as uint] as u32
_ascii_upper(cp u32) u32: _ASCII_UPPER[cp as uint] as u32

_lower(cp,page uint) uint: _code(cp,page,_LOWER[..],_LOWER_LEAF[..])
_upper(cp,page uint) uint: _code(cp,page,_UPPER[..],_UPPER_LEAF[..])

pkg lower(cp u32) u32:
 c=cp as uint
 if cp<128: return _ascii_lower(cp)
 page=_page(c)
 if page==0: return cp
 _simple(c,_LOWER_DELTA[_lower(c,page)]) as u32

pkg upper(cp u32) u32:
 c=cp as uint
 if cp<128: return _ascii_upper(cp)
 page=_page(c)
 if page==0: return cp
 _simple(c,_UPPER_DELTA[_upper(c,page)]) as u32

pkg full(cp uint,uppercase bool) uint:
 if cp<128: return if uppercase: (_ascii_upper(cp as u32) as uint) else: (_ascii_lower(cp as u32) as uint)
 page=_page(cp)
 if page==0: return cp
 if uppercase: return _full(cp,_upper(cp,page),_UPPER_DELTA[..],_UPPER_FULL[..])
 _full(cp,_lower(cp,page),_LOWER_DELTA[..],_LOWER_FULL[..])

pkg fold(cp uint) uint:
 if cp<128: return (_ascii_lower(cp as u32) as uint)
 page=_page(cp)
 if page==0: return cp
 code=_code(cp,page,_FOLD[..],_LOWER_LEAF[..])
 _full(cp,code,_LOWER_DELTA[..],_LOWER_FULL[..])
"""
    emit(args, "_unicode_case_data", body)
    print(f"{size} bytes")


if __name__ == "__main__":
    main()
