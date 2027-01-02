"""Check or regenerate the RFC 5892 and 5893 data for internationalized mailbox domains."""

from unicode_data import arguments, array, emit, records, unique

SIZE = 0x110000


def ranges(ucd, name, values):
    out = bytearray(SIZE)
    for lo, hi, fields in records(ucd, name):
        if value := values.get(fields[0]):
            out[lo:hi + 1] = bytes([value]) * (hi + 1 - lo)
    return out


def allowed(ucd):
    # RFC 5892 sections 2 and 3. Only letters, decimal digits and marks can pass the final rule.
    cats = dict.fromkeys("Ll Lu Lo Nd Lm Mn Mc".split(), 1)
    out = ranges(ucd, "extracted/DerivedGeneralCategory", cats)
    # NFKC_CF covers instability under NFKC and folding as well as default ignorables.
    for file, keys in [("DerivedNormalizationProps", ["NFKC_CF"]),
                       ("DerivedCoreProperties", ["Default_Ignorable_Code_Point"]),
                       ("PropList", ["White_Space", "Noncharacter_Code_Point"]),
                       ("HangulSyllableType", ["L", "V", "T"])]:
        for lo, hi, fields in records(ucd, file):
            if fields[0] in keys:
                out[lo:hi + 1] = bytes(hi + 1 - lo)
    for lo, hi in [(0x20d0, 0x20ff), (0x1d100, 0x1d1ff), (0x1d200, 0x1d24f)]:
        out[lo:hi + 1] = bytes(hi + 1 - lo)
    out[45] = 1
    for cp in [0x640, 0x7fa, 0x302e, 0x302f, *range(0x3031, 0x3036), 0x303b]:
        out[cp] = 0
    for cp in [0xdf, 0x3c2, 0x6fd, 0x6fe, 0xf0b, 0x3007]:
        out[cp] = 1
    for cp in [0xb7, 0x375, 0x5f3, 0x5f4, 0x30fb, *range(0x660, 0x66a), *range(0x6f0, 0x6fa)]:
        out[cp] = 2
    out[0x200c] = out[0x200d] = 3
    return out


def generate(args):
    ucd = args.ucd
    valid = allowed(ucd)
    bidi = ranges(ucd, "extracted/DerivedBidiClass",
                  dict(L=1, R=2, AL=2, AN=4, EN=8, NSM=16, ES=32, CS=32, ET=32, ON=32, BN=32))
    virama = ranges(ucd, "extracted/DerivedCombiningClass", {"9": 128})
    joining = ranges(ucd, "extracted/DerivedJoiningType", dict(L=1, R=2, D=3, T=4))
    script = ranges(ucd, "Scripts", dict(Greek=8, Hebrew=16, Katakana=32, Hiragana=32, Han=32))
    if any(valid[0x40000:]):
        raise ValueError("Unexpected IDNA character above plane 3")
    values = [0] * 0x40000
    for cp, kind in enumerate(valid[:len(values)]):
        if kind:
            if not bidi[cp]:
                raise ValueError(f"Missing direction for U+{cp:04X}")
            values[cp] = (bidi[cp] | (64 if kind > 1 else 0) | virama[cp]
                          | (joining[cp] | script[cp]) << 8)
    codes, flags = unique(values, 1)
    index, leaves = unique(codes, 4)
    pages, blocks = unique(index, 32)
    if max(max(pages), max(blocks), max(leaves)) >= 256:
        raise ValueError("IDNA table index exceeds a byte")
    size = len(pages) + len(blocks) + len(leaves) + 2 * len(flags)
    body = """
// tools/unicode_idna.py. Zero means disallowed. The low six bits select one RFC 5893 class.
pkg const LEFT=1
pkg const RIGHT=2
pkg const AN=4
pkg const EN=8
pkg const NSM=16
pkg const CONTEXT=64
pkg const VIRAMA=128
pkg const JOIN_LEFT=256
pkg const JOIN_RIGHT=512
pkg const TRANSPARENT=1024
pkg const GREEK=2048
pkg const HEBREW=4096
pkg const JAPANESE=8192

"""
    body += array("_PAGES", "byte", pages) + array("_BLOCKS", "byte", blocks)
    body += array("_LEAVES", "byte", leaves) + array("_FLAGS", "u16", flags)
    body += """
pkg get(cp uint) uint:
 if cp>=0x40000: return 0
 page=_PAGES[cp>>7] as uint
 block=_BLOCKS[(page<<5)|((cp>>2)&31)] as uint
 _FLAGS[_LEAVES[(block<<2)|(cp&3)]]
"""
    print(f"{sum(bool(v) for v in values)} valid or contextual code points, {size} bytes")
    emit(args, "_tls_idna_data", body)


if __name__ == "__main__":
    generate(arguments(__doc__))
