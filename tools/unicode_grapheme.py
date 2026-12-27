"""Generate the UAX #29 extended grapheme cluster properties from Unicode 17.0.0."""

from unicode_data import arguments, array, emit, records

GCB = "Other CR LF Control L V T LV LVT Extend ZWJ SpacingMark Prepend Regional_Indicator".split()
INCB = {"Consonant": 16, "Linker": 32, "Extend": 48}
PICTOGRAPH = 64


def properties(ucd):
    data = bytearray(0x110000)
    for lo, hi, (name,) in records(ucd, "auxiliary/GraphemeBreakProperty"):
        data[lo:hi + 1] = bytes([GCB.index(name)]) * (hi - lo + 1)
    for file, key in (("DerivedCoreProperties", "InCB"), ("emoji/emoji-data", "Extended_Pictographic")):
        for lo, hi, fields in records(ucd, file):
            if fields[0] == key:
                flag = PICTOGRAPH if key == "Extended_Pictographic" else INCB[fields[1]]
                for cp in range(lo, hi + 1):
                    data[cp] |= flag
    return data


def tables(data):
    # Hangul syllables alternate between one LV and 27 LVT.
    assert data[0xac00:0xd7a4] == bytes([GCB.index("LV")] + [GCB.index("LVT")] * 27) * 399
    assert not any(data[0x20000:0xe0000]) and not any(data[0xe1000:])
    data = data[:0x20000] + data[0xe0000:0xe1000]
    data[0xac00:0xd7a4] = bytes(0xd7a4 - 0xac00)
    pages, runs = [0], []
    for base in range(0, len(data), 512):
        for offset, value in enumerate(data[base:base + 512]):
            if not offset or value != data[base + offset - 1]:
                runs.append((offset << 7) | value)
        pages.append(len(runs))
    assert max(runs) < 65536 and len(runs) < 65536
    print(f"{len(pages) - 1} pages, {len(runs)} runs, {2 * (len(pages) + len(runs))} bytes")
    return array("_PAGES", "u16", pages) + array("_RUNS", "u16", runs)


def main():
    args = arguments(__doc__)
    constants = {name.upper(): i for i, name in enumerate(GCB) if i}
    constants.update({"INC_" + key.upper(): value for key, value in INCB.items()})
    constants["PICTOGRAPH"] = PICTOGRAPH
    body = "// Regenerate with tools/unicode_grapheme.py UCD.zip --write.\n"
    body += "".join(f"pkg const {name}={value}\n" for name, value in constants.items())
    body += "\n// In each 512-code-point page, run starts use the top nine bits and properties use the low seven.\n"
    body += tables(properties(args.ucd))
    body += """
pkg lookup(cp uint) uint:
 if 0xac00<=cp<=0xd7a3: return if (cp-0xac00)%28==0: LV else: LVT
 if cp>=0x20000:
  if !(0xe0000<=cp<0xe1000): return 0
  cp-=0xc0000
 page=cp>>9
 lo=_PAGES[page] as uint
 hi=_PAGES[page+1] as uint
 while lo+1<hi:
  mid=(lo+hi)>>1
  if _RUNS[mid]>>7<=(cp&511): lo=mid else: hi=mid
 _RUNS[lo]&127
"""
    emit(args, "_unicode_breaks", body)


if __name__ == "__main__":
    main()
