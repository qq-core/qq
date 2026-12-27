"""Generate simple and full default case mappings and folds from Unicode 17.0.0."""

from unicode_data import arguments, array, emit, records


def ranges(simple, full, expansions):
    # Keep a scalar target for every run. A full mapping can override it at a single code point.
    keys = sorted((simple.keys() | full.keys()) - set(range(128)))
    out = []
    i = 0
    while i < len(keys):
        start = keys[i]
        target = simple.get(start, start)
        extra = 0
        step = 1
        end = start
        if start in full:
            seq = full[start]
            assert 2 <= len(seq) <= 3 and all(0 < c <= 0x10ffff for c in seq)
            packed = sum(c << (21 * j) for j, c in enumerate(seq))
            extra = expansions.setdefault(packed, len(expansions) + 1)
        else:
            if i + 1 < len(keys) and keys[i + 1] == start + 2:
                step = 2
            while i + 1 < len(keys) and keys[i + 1] == end + step:
                cp = keys[i + 1]
                if cp in full or simple[cp] - cp != target - start:
                    break
                end = cp
                i += 1
        assert end - start < 256 and extra < 1024
        out.append(start << 40 | (end - start) << 32 | (step - 1) << 31 | extra << 21 | target)
        i += 1
    return out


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

    pages = bytearray(0x1100)
    expansions = {}
    size = 0
    body = """import std/sort

// Each entry packs the start, span, alternate flag, expansion index and simple target.
"""
    maps = [("LOWER", lower, low_full), ("UPPER", upper, up_full), ("FOLD", folded, fold_full)]
    for i, (name, single, full) in enumerate(maps):
        rows = ranges(single, full, expansions)
        for cp in single.keys() | full.keys():
            pages[cp >> 8] |= 1 << i
        body += array("_" + name, "uint", rows)
        size += 8 * len(rows)
    pages = pages.rstrip(b"\0")
    body += array("_PAGES", "byte", pages) + array("_EXPAND", "uint", expansions)
    body += """
// Full mappings pack up to three scalars, first scalar in the low 21 bits.
_map(cp uint,rows const []uint,bit byte,full bool) uint:
 page=cp>>8
 if page>=_PAGES.len||_PAGES[page]&bit==0: return cp
 i=sort.lower_bound(rows,(cp+1)<<40)
 if i==0: return cp
 row=rows[i-1]
 off=cp-(row>>40)
 if off>((row>>32)&255)||((row>>31)&off&1)!=0: return cp
 extra=(row>>21)&1023
 if full&&extra!=0: return _EXPAND[extra-1]
 (row&0x1fffff)+off

pkg lower(cp uint,full bool) uint:
 if cp<128: return if 'A'<=cp<='Z': cp+32 else: cp
 _map(cp,_LOWER[..],1,full)

pkg upper(cp uint,full bool) uint:
 if cp<128: return if 'a'<=cp<='z': cp-32 else: cp
 _map(cp,_UPPER[..],2,full)

pkg fold(cp uint) uint:
 if cp<128: return lower(cp,false)
 _map(cp,_FOLD[..],4,true)
"""
    emit(args, "_unicode_case_data", body)
    print(f"{len(expansions)} expansions, {size + len(pages) + 8 * len(expansions)} bytes")


if __name__ == "__main__":
    main()
