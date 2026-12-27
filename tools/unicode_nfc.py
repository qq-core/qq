"""Generate the Unicode 17 canonical mappings, combining classes and composition index."""

from unicode_data import arguments, array, emit, records


def generate(args):
    excluded = set()
    for lo, hi, fields in records(args.ucd, "DerivedNormalizationProps"):
        if fields[0] == "Full_Composition_Exclusion":
            excluded.update(range(lo, hi + 1))

    classes = {}
    mappings = {}
    pairs = {}
    sparse = {}
    # Dense singleton blocks need just a target. A zero entry has no decomposition.
    cjk = [0] * 512
    supplement = [0] * 544
    pages = bytearray(0x1100)
    for cp, _, fields in records(args.ucd, "UnicodeData"):
        if ccc := int(fields[2]):
            classes[cp] = ccc
            pages[cp >> 8] |= 16
        if not fields[4] or fields[4].startswith("<"):
            continue
        components = [int(item, 16) for item in fields[4].split()]
        assert 1 <= len(components) <= 2
        first, second = components[0], components[1] if len(components) == 2 else 0
        pages[cp >> 8] |= 1 << ((cp >> 6) & 3)
        mappings[cp] = first, second
        if 0xf900 <= cp <= 0xfaff or 0x2f800 <= cp <= 0x2fa1f:
            assert not second and cp in excluded
            if cp < 0x10000:
                cjk[cp - 0xf900] = first
            else:
                supplement[cp - 0x2f800] = first
            continue
        if cp not in excluded:
            assert second and (first, second) not in pairs
            pairs[first, second] = len(sparse)
            pages[second >> 8] |= 32
        sparse[cp] = first, second

    # UAX #15 also composes Hangul L+V and LV+T algorithmically.
    pages[0x11] |= 32
    pages = pages.rstrip(b"\0")
    order = [pairs[key] for key in sorted(pairs)]
    changes = {cp for cp, ccc in classes.items() if classes.get(cp - 1) != ccc}
    changes.update(cp + 1 for cp in classes if cp + 1 not in classes)
    runs = [cp << 8 | classes.get(cp, 0) for cp in sorted(changes)]

    # A three-element stack holds every pending right component in this UCD.
    for root in mappings:
        cp = root
        for _ in range(3):
            if cp not in mappings:
                break
            cp, second = mappings[cp]
            assert second not in mappings
        assert cp not in mappings
    rows = [cp << 42 | first << 21 | second for cp, (first, second) in sparse.items()]

    emit(args, "_unicode_decomp", """import std/sort

// Three 21-bit fields hold the scalar and its direct canonical mapping. Zero ends a singleton.
""" + array("_MAP", "uint", rows) + """
// The two CJK compatibility ideograph blocks map directly to single scalars.
""" + array("_CJK", "u32", cjk) + array("_SUPPLEMENT", "u32", supplement) + """
pkg record(i uint) uint: _MAP[i]

pkg mapping(cp uint) uint:
 if 0xf900<=cp<=0xfaff: return (_CJK[cp-0xf900] as uint)<<21
 if 0x2f800<=cp<=0x2fa1f: return (_SUPPLEMENT[cp-0x2f800] as uint)<<21
 i=sort.lower_bound(_MAP[..],cp<<42)
 if i<_MAP.len&&_MAP[i]>>42==cp: return _MAP[i]&((1<<42)-1)
 0
""")
    emit(args, "_unicode_compose", """import std/sort
import std/_unicode_decomp as d

// A bit per 64 scalars flags decompositions. Bits 4 and 5 mark nonzero classes and second components per page.
""" + array("_PAGES", "byte", pages) + """
pkg flags(cp uint) uint: if cp>>8<_PAGES.len: _PAGES[cp>>8] else: 0

// Sorted transitions of the canonical combining class, including returns to zero.
""" + array("_CCC", "u32", runs) + """
pkg ccc(cp uint) uint:
 i=sort.upper_bound(_CCC[..],((cp<<8)|255) as u32)
 if i==0: 0 else: _CCC[i-1]&255

// Indices into the direct mappings, sorted by component pair with all exclusions removed.
""" + array("_PAIRS", "u16", order) + """
pkg compose(a,b uint) uint:
 key=(a<<21)|b
 lo=0;hi=_PAIRS.len
 while lo<hi:
  mid=(lo+hi)>>1
  row=d.record(_PAIRS[mid] as uint)
  value=row&((1<<42)-1)
  if value<key: lo=mid+1 elif value>key: hi=mid else: return row>>42
 0
""")
    size = 8 * len(sparse) + 2 * len(order) + 4 * len(runs) + len(pages)
    size += 4 * (len(cjk) + len(supplement))
    print(f"NFC {len(mappings)} decompositions, {len(order)} pairs, {len(runs)} class changes, {size} bytes")


if __name__ == "__main__":
    generate(arguments(__doc__))
