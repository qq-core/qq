"""Check or regenerate std/_unicode_props.qq from the official UCD.zip."""

import textwrap

from unicode_data import ROOT, arguments, array, emit, records

CATEGORIES = "Cn Lu Ll Lt Lm Lo Nd Nl No Mn Mc Me Pc Pd Ps Pe Pi Pf Po Sm Sc Sk So Zs Zl Zp Cc Cf Cs Co".split()
FLAGS = {"Lowercase": 32, "Uppercase": 64, "White_Space": 128, "ID_Start": 256, "ID_Continue": 512,
         "Case_Ignorable": 1024}


def properties(ucd):
    data = [0] * 0x110000
    for lo, hi, (name,) in records(ucd, "extracted/DerivedGeneralCategory"):
        data[lo:hi + 1] = [CATEGORIES.index(name)] * (hi + 1 - lo)
    for source in ("DerivedCoreProperties", "PropList"):
        for lo, hi, fields in records(ucd, source):
            if bit := FLAGS.get(fields[0]):
                for i in range(lo, hi + 1):
                    data[i] |= bit
    return data


def unique(items, width):
    """Return the block number of each item group and the concatenated distinct blocks."""
    index, blocks = [], {}
    for start in range(0, len(items), width):
        block = tuple(items[start:start + width])
        index.append(blocks.setdefault(block, len(blocks)))
    return index, [n for block in blocks for n in block]


def generate(args):
    data = properties(args.ucd)
    # Planes 4 to 13 have no assigned code points. The two private use planes are identical.
    assert not any(data[0x40000:0xe0000]) and data[0xf0000:0x100000] == data[0x100000:]
    codes, flags = unique(data[:0x40000] + data[0xe0000:0x100000], 1)
    index, leaves = unique(codes, 8)
    pages, blocks = unique(index, 32)
    # Each word holds eight six-bit property indices, addressed with a shift and a mask.
    words = [sum(k << (6 * j) for j, k in enumerate(leaves[i:i + 8])) for i in range(0, len(leaves), 8)]
    size = len(pages) + len(blocks) * 2 + len(words) * 8 + len(flags) * 2 + 256
    assert size <= 50 * 1024 and max(pages) <= 255 and max(leaves) < 64 and max(blocks) <= 65535
    # SDK archives ship .qq sources, so include the notice with the tables.
    notice = (ROOT / "std/UNICODE-LICENSE.txt").read_text(encoding="utf-8")
    body = "".join("// " + line + "\n" if line else "//\n"
                   for p in notice.splitlines() for line in textwrap.wrap(p, 110) or [""])
    body += "\n// tools/unicode_properties.py stores a category in bits 0..4 and binary properties above it.\n"
    for name, bit in FLAGS.items():
        body += f"pkg const {name.upper()}={bit}\n"
    body += "\n" + array("_ASCII", "u16", data[:128])
    body += array("_PAGES", "byte", pages)
    body += array("_BLOCKS", "u16", blocks)
    body += array("_LEAVES", "uint", words)
    body += array("_FLAGS", "u16", flags)
    body += """
// A page holds 32 blocks of 8 code points. Identical pages, blocks and property sets share entries.
pkg get(cp u32) uint: if cp<128: _ASCII[cp] else: _lookup(cp)

_lookup(cp u32) uint:
 if cp>=0x40000:
  if cp<0xe0000||cp>0x10ffff: return 0
  cp-=if cp<0x100000: 0xa0000 else: 0xb0000
 page=_PAGES[cp>>8] as uint
 block=_BLOCKS[(page<<5)|((cp>>3)&31)] as uint
 leaf=_LEAVES[block]
 _FLAGS[(leaf>>((cp&7)*6))&63]
"""
    print(f"{len(data)} code points, {len(flags)} property sets, {size} bytes")
    emit(args, "_unicode_props", body)


if __name__ == "__main__":
    generate(arguments(__doc__))
