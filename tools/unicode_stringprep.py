"""Check or regenerate the Unicode 3.2 tables for RFC 4518 caseIgnoreMatch."""

import argparse
import hashlib
import stringprep
from unicodedata import ucd_3_2_0 as ucd

from unicode_data import ROOT, array

# Independently derived from RFC 3454 A.1, B.2 and C and RFC 4518 §2 and Appendix A.
# Pin the result because stringprep can delegate lowercase mappings to the host.
DIGEST = "196f859a05a2f76c73c97883bd3adf0b51ff3d6b0f68fcbdd59f251d9ccc7bf1"


def prepare(cp):
    char = chr(cp)
    group = ucd.category(char)
    if 9 <= cp <= 13 or cp == 0x85:
        return " "
    if group in ("Cc", "Cf") or cp in (0xad, 0x1806, 0x34f, 0x200b, 0xfffc):
        return ""
    if 0x180b <= cp <= 0x180d or 0xfe00 <= cp <= 0xfe0f:
        return ""
    if group.startswith("Z"):
        return " "
    if group in ("Cn", "Co", "Cs") or cp == 0xfffd:
        return None
    # The control mappings already removed the C.8 formatting characters.
    # U+0340 and U+0341 normalize to permitted combining marks before the prohibition step.
    value = ucd.normalize("NFKC", stringprep.map_table_b2(char))
    if any(stringprep.in_table_c8(c) for c in value):
        return None
    return value


def emit(write, module, body):
    path = ROOT / "std" / (module + ".qq")
    text = "// Unicode 3.2 from tools/unicode_stringprep.py. See _unicode_props.qq for the Unicode data licence.\n" + body
    if any(len(s) > 120 for s in text.splitlines()) or len(text.splitlines()) > 500:
        raise SystemExit(f"{path.name} exceeds 120 columns or 500 lines")
    if write:
        path.write_bytes(text.encode())
    elif path.read_text(encoding="utf-8") != text:
        raise SystemExit(f"{path.name} differs from RFC 4518")


def generate(write):
    digest = hashlib.sha256()
    ranges, values, texts = [], [], {}
    prev = None
    for cp in range(0x110000):
        s = prepare(cp)
        # The normative list in RFC 4518 Appendix A differs at three positions.
        mark = (ucd.category(chr(cp)).startswith("M") and cp != 0x5bd) or cp in (0x94e, 0x94f)
        raw = b"\xff" if s is None else s.encode()
        digest.update(bytes((mark, len(raw))) + raw)
        if cp >= 0x40000:
            expected = "" if cp == 0xe0001 or 0xe0020 <= cp <= 0xe007f else None
            if s != expected or mark:
                raise ValueError(f"unexpected character U+{cp:04X}")
            continue
        if s is None:
            code = 0
        elif s == chr(cp):
            code = 1
        elif not s:
            code = 2
        else:
            code = len(values) + 3
            if len(s) == 1 and ord(s) <= 0xffff:
                values.append(ord(s))
            else:
                values.append(0xd800 + texts.setdefault(raw, len(texts)))
        if prev != (mark, code):
            ranges.append(cp | code << 18 | mark << 31)
        prev = mark, code + int(code >= 3)
    if digest.hexdigest() != DIGEST:
        raise ValueError(f"unexpected stringprep data {digest.hexdigest()}")
    offsets = [0]
    for value in texts:
        offsets.append(offsets[-1] + len(value))
    if len(values) + 3 > 8192 or len(texts) > 2048 or offsets[-1] >= 65536:
        raise ValueError("RFC 4518 data exceeds its packed representation")
    table = array("_RANGES", "u32", ranges) + array("_VALUES", "u16", values)
    table += """
// Low 18 bits hold the first scalar. Bit 31 records the combining mark property.
// The middle 13 bits select a constant action or a run of successive replacements.
_entry(cp uint) uint:
 if cp>=0x40000:
  if cp==0xe0001||0xe0020<=cp&&cp<=0xe007f: return 2<<18
  return 0
 lo=0;hi=_RANGES.len
 while lo+1<hi:
  m=(lo+hi)/2
  if (_RANGES[m] as uint)&0x3ffff<=cp: lo=m
  else: hi=m
 _RANGES[lo]

pkg mark(cp uint) bool: _entry(cp)>>31!=0

// Zero maps to nothing. Surrogate slots index the expansion table.
pkg mapped(cp uint) ?uint:
 entry=_entry(cp)
 code=(entry>>18)&8191
 if code==0: return none
 if code==1: return cp
 if code==2: return 0
 _VALUES[code-3+cp-(entry&0x3ffff)]
"""
    emit(write, "_tls_prep_data", table)
    text = array("_OFF", "u16", offsets) + array("_TEXT", "byte", b"".join(texts))
    text += """
pkg expansion(i uint) str: _TEXT[_OFF[i].._OFF[i+1]] as str
"""
    emit(write, "_tls_prep_text", text)
    size = 4 * len(ranges) + 2 * (len(values) + len(offsets)) + offsets[-1]
    print(f"{len(ranges)} ranges, {len(values)} replacements, {len(texts)} strings, {size} bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="regenerate tables instead of checking them")
    generate(parser.parse_args().write)
