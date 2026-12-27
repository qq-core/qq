"""Generate the Unicode 17 canonical mappings, combining classes and composition index."""

from unicode_data import arguments, array, emit, records, unique

MAPPED, HAN, MAYBE, EXPAND = 252, 253, 254, 255


def generate(args):
    excluded = set()
    # Quick_Check No and Maybe scalars need processing, as do marks with nonzero classes.
    values = bytearray(0x110000)
    required = set()
    for lo, hi, fields in records(args.ucd, "DerivedNormalizationProps"):
        if fields[0] == "Full_Composition_Exclusion":
            excluded.update(range(lo, hi + 1))
        elif fields[0] == "NFC_QC" and fields[1] != "Y":
            if fields[1] == "N":
                required.update(range(lo, hi + 1))
            values[lo:hi + 1] = bytes([MAYBE]) * (hi - lo + 1)

    mappings = {}
    pairs = set()
    sparse = {}
    # Dense singleton blocks need just a target. A zero entry has no decomposition.
    cjk = [0] * 512
    supplement = [0] * 544

    for cp, _, fields in records(args.ucd, "UnicodeData"):
        if ccc := int(fields[2]):
            assert ccc < MAPPED
            values[cp] = ccc
        if not fields[4] or fields[4].startswith("<"):
            continue
        components = [int(item, 16) for item in fields[4].split()]
        assert 1 <= len(components) <= 2
        first, second = components[0], components[1] if len(components) == 2 else 0
        mappings[cp] = first, second
        values[cp] = EXPAND if values[cp] else MAPPED
        if 0xf900 <= cp <= 0xfaff or 0x2f800 <= cp <= 0x2fa1f:
            assert not second and cp in excluded and values[cp] == EXPAND
            values[cp] = HAN
            if cp < 0x10000:
                cjk[cp - 0xf900] = first
            else:
                supplement[cp - 0x2f800] = first
            continue
        if cp not in excluded:
            assert second and (first, second) not in pairs
            pairs.add((first, second))
        sparse[cp] = first, second

    assert required <= mappings.keys()
    # UAX #15 also composes Hangul L+V and LV+T algorithmically.
    assert all(second >> 8 != 0x11 for _, second in pairs)
    assert all(values[second] not in (0, MAPPED) for _, second in pairs)
    for start, end in ((0x1161, 0x1176), (0x11a8, 0x11c3)):
        assert all(values[cp] == MAYBE for cp in range(start, end))
    assert not any(values[:0xc0])

    # Pages cover 256 scalars, with eight blocks of eight groups of four scalars.
    values = values.rstrip(b"\0")
    values.extend(bytes(-len(values) % 256))
    index, leaves = unique(values, 4)
    blocks, groups = unique(index, 8)
    # Reserve page zero for the all-zero page. The first Latin page contains mappings.
    ids, parts = unique([0] * 8 + blocks, 8)
    ids = ids[1:]
    assert not any(leaves[:4]) and not any(groups[:8])
    assert max(ids + blocks + index) < 256

    # A three-element stack holds every pending right component in this UCD.
    for root in mappings:
        cp = root
        for _ in range(3):
            if cp not in mappings:
                break
            cp, second = mappings[cp]
            assert second not in mappings
        assert cp not in mappings
        # A quick starter must still begin a new segment after full decomposition.
        assert values[root] != MAPPED or not values[cp]

    # CJK targets are terminal starters on plane 0 or 2. Zero marks an unmapped slot.
    han = cjk + supplement
    assert all(cp >> 16 in (0, 2) and cp not in mappings and not values[cp] for cp in han)
    planes = [sum((cp >> 17) << j for j, cp in enumerate(han[i:i + 64])) for i in range(0, len(han), 64)]

    # Sparse scalars and components fit 17 bits. The remaining 13 bits link pairs that share a bucket.
    assert len(sparse) < 1 << 13
    buckets = [0] * 512
    sizes = [0] * len(buckets)
    rows = []
    for cp, (first, second) in sorted(sparse.items()):
        assert (cp | first | second) < 1 << 17
        link = 0
        if cp not in excluded:
            key = (17 * first + second) % len(buckets)
            link, buckets[key] = buckets[key], len(rows) + 1
            sizes[key] += 1
        rows.append(cp << 47 | link << 34 | first << 17 | second)
    assert sum(sizes) == len(pairs) and max(sizes) <= 6

    emit(args, "_unicode_decomp", """import std/sort

// Bits 47..63 store the source scalar, bits 34..46 link composition pairs, 17..33 and 0..16 hold components.
pkg const BITS=17
pkg const MASK=(1<<BITS)-1
pkg const PAIR_MASK=(1<<34)-1

""" + array("_MAP", "uint", rows) + """
// The two CJK compatibility ideograph blocks map directly to single scalars.
""" + array("_CJK", "u16", [cp & 65535 for cp in han]) + array("_PLANE", "uint", planes) + """
pkg record(i uint) uint: _MAP[i]

// One bit per slot selects plane 0 or plane 2.
pkg han(cp uint) uint:
 i=if cp<0x10000: cp-0xf900 else: 512+cp-0x2f800
 plane=(_PLANE[i>>6]>>(i&63))&1
 (plane<<17)|(_CJK[i] as uint)

// Only MAPPED and EXPAND scalars enter the sparse table. Each has exactly one row.
pkg mapping(cp uint) uint:
 i=sort.lower_bound(_MAP[..],cp<<47)
 _MAP[i]&PAIR_MASK
""")
    emit(args, "_unicode_compose", """import std/_unicode_decomp as d

""" + array("_PAGES", "byte", ids) + f"""
// Zero and MAPPED are class-zero NFC_Quick_Check=Yes starters. Only MAPPED decomposes before a mark.
// HAN maps a CJK singleton, MAYBE can join the prior starter, and EXPAND requires canonical decomposition.
// Other codes hold the nonzero combining class.
pkg const MAPPED={MAPPED}
pkg const HAN={HAN}
pkg const MAYBE={MAYBE}
pkg const EXPAND={EXPAND}

""" + array("_BLOCKS", "byte", parts) + array("_GROUPS", "byte", groups) + array("_CLASS", "byte", leaves) + """
pkg value(cp uint) uint:
 if cp>>8>=_PAGES.len: return 0
 id=_PAGES[cp>>8] as uint
 if id==0: return 0
 block=_BLOCKS[(id<<3)|((cp>>5)&7)] as uint
 group=_GROUPS[(block<<3)|((cp>>2)&7)] as uint
 _CLASS[(group<<2)|(cp&3)]

// A bucket holds a one-based index into the direct mappings. Zero ends the chain.
""" + array("_HEAD", "u16", buckets) + """
pkg compose(a,b uint) uint:
 if (a|b)>d.MASK: return 0
 key=(a<<d.BITS)|b
 i=_HEAD[(17*a+b)%_HEAD.len] as uint
 while i!=0:
  row=d.record(i-1)
  if row&d.PAIR_MASK==key: return row>>47
  i=(row>>34)&0x1fff
 0
""")
    size = 8 * len(rows) + 2 * len(buckets) + len(ids)
    size += len(parts) + len(groups) + len(leaves)
    size += 2 * len(han) + 8 * len(planes)
    print(f"NFC {len(mappings)} decompositions, {len(pairs)} pairs, {len(parts) // 8} pages, {size} bytes")


if __name__ == "__main__":
    generate(arguments(__doc__))
