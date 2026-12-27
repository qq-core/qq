"""Check the public Unicode API on every code point using the pinned UCD.zip and a local qq compiler."""

import os
import subprocess
import tempfile
from pathlib import Path

from unicode_data import ROOT, arguments, records
from unicode_properties import CATEGORIES


def run(args, source, data=None):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "unicode_check.qq"
        path.write_text(source, encoding="utf-8")
        os.environ["QQ_STD"] = str(ROOT / "std")
        return subprocess.check_output([args.qq, "run", "--release", "-t", args.target, path], input=data)


def check_properties(args):
    # Read UnicodeData's First/Last ranges independently of the generator's DerivedGeneralCategory.
    categories = ["Cn"] * 0x110000
    for cp, _, fields in records(args.ucd, "UnicodeData"):
        if fields[0].endswith(", First>"):
            start = cp
        else:
            lo = start if fields[0].endswith(", Last>") else cp
            categories[lo:cp + 1] = [fields[1]] * (cp + 1 - lo)

    groups = dict(letter="L", titlecase="Lt", number="N", decimal_digit="Nd", alphanumeric=("L", "N"),
                  control="Cc", punctuation="P", symbol="S", mark="M")
    flags = dict(lowercase="Lowercase", uppercase="Uppercase", whitespace="White_Space",
                 id_start="ID_Start", id_continue="ID_Continue")
    masks = {tag: sum(1 << i for i, prefix in enumerate(groups.values()) if tag.startswith(prefix))
             for tag in CATEGORIES}
    expected = [masks[tag] for tag in categories]
    bits = {name: 1 << i for i, name in enumerate(flags.values(), len(groups))}
    for name in ("DerivedCoreProperties", "PropList"):
        for lo, hi, fields in records(args.ucd, name):
            if bit := bits.get(fields[0]):
                for cp in range(lo, hi + 1):
                    expected[cp] |= bit

    code = "import std/unicode as u\nimport std/io\nmain()!write uses io:\n"
    for i, tag in enumerate(CATEGORIES):
        code += f" assert((u.Category.{tag} as uint)=={i})\n"
    code += """ out byte[12288]
 for page..272:
  for i..4096:
   c=(page*4096+i) as u32
   m=0
"""
    for i, name in enumerate([*groups, *flags]):
        code += f"   if u.is_{name}(c): m|={1 << i}\n"
    got = run(args, code + """   out[3*i]=u.category(c) as byte
   out[3*i+1]=m as byte
   out[3*i+2]=(m>>8) as byte
  io.write_stdout(out[..] as str)?
""")
    if len(got) != 3 * len(categories):
        raise ValueError(f"unexpected output size {len(got)}")
    for cp, (tag, mask) in enumerate(zip(categories, expected)):
        off = 3 * cp
        if CATEGORIES[got[off]] != tag or got[off + 1] | (got[off + 2] << 8) != mask:
            raise ValueError(f"U+{cp:04X} expected {tag} flags {mask:#x}, got {got[off:off + 3].hex()}")
    print(f"All {len(categories)} code points matched the UCD for category and {len(groups) + len(flags)} predicates")


def sequence(field):
    return "".join(chr(int(cp, 16)) for cp in field.split()).encode()


def sigma_contexts(ucd, lower):
    cased, ignored = set(), set()
    for lo, hi, fields in records(ucd, "DerivedCoreProperties"):
        if fields[0] == "Cased":
            cased.update(range(lo, hi + 1))
        elif fields[0] == "Case_Ignorable":
            ignored.update(range(lo, hi + 1))

    for cp in sorted({c + d for c in cased | ignored for d in (-1, 0, 1)}):
        x = chr(cp)
        y = lower[cp].decode() if cp in lower else x
        # Between two sigmas, skipping x exposes a cased letter in either direction.
        left, right = ("σ", "ς") if cp in cased or cp in ignored else ("ς", "σ")
        yield f"AΣ{x}Σ".encode(), f"a{left}{y}{right}".encode()
        # At an edge, x must itself be cased and not ignored.
        left, right = ("σ", "ς") if cp in cased and cp not in ignored else ("ς", "σ")
        yield f"{x}Σ".encode(), f"{y}{right}".encode()
        last = "ς" if x == "Σ" else y
        yield f"AΣ{x}".encode(), f"a{left}{last}".encode()


def check_case(args):
    # Test one scalar at a time to keep default casing independent of its neighbours.
    lower, upper = {}, {}
    for cp, _, fields in records(args.ucd, "UnicodeData"):
        if fields[12]:
            lower[cp] = chr(int(fields[12], 16)).encode()
        if fields[11]:
            upper[cp] = chr(int(fields[11], 16)).encode()
    full_lower, full_upper = lower.copy(), upper.copy()
    for cp, _, fields in records(args.ucd, "SpecialCasing"):
        if not fields[3]:
            full_lower[cp] = sequence(fields[0])
            full_upper[cp] = sequence(fields[2])
    got = run(args, """import std/unicode as u
import std/io

main()!write|short|badscalar uses io alloc:
 out=Buf{}
 for page..272:
  out.clear()
  for i..4096:
   cp=page*4096+i
   if !u.is_scalar(cp): continue
   raw byte[4]
   n=u.encode(cp,raw[..])?
   s=raw[..n] as str
   u.push(&out,u.to_lower(cp as u32) as uint)?
   u.push(&out,u.to_upper(cp as u32) as uint)?
   lo=u.to_lower_str(s)
   hi=u.to_upper_str(s)
   out.push_byte(lo.len as byte)
   out.push(lo)
   out.push_byte(hi.len as byte)
   out.push(hi)
  io.write_stdout(out.as_str())?
""")
    pos = 0
    for cp in range(0x110000):
        if 0xd800 <= cp <= 0xdfff:
            continue
        s = chr(cp).encode()
        lo, hi = full_lower.get(cp, s), full_upper.get(cp, s)
        expected = lower.get(cp, s) + upper.get(cp, s) + bytes([len(lo)]) + lo + bytes([len(hi)]) + hi
        if not got.startswith(expected, pos):
            raise ValueError(f"case mismatch for U+{cp:04X} at byte {pos}")
        pos += len(expected)
    if pos != len(got):
        raise ValueError("trailing case output")
    print("Simple and full case mappings matched for all Unicode scalars")
    contexts = sigma_contexts(args.ucd, full_lower)
    check_vectors(args, "Final sigma", contexts, """matches(src,want str) bool!badutf8 uses alloc:
 got=u.to_lower_str(src)
 got.as_str()==want
""")


def check_vectors(args, name, vectors, compare):
    # UCD conformance cases fit a one-byte length per field. Keep failures tied to the original input.
    data = bytearray()
    count = 0
    for src, want in vectors:
        data.extend((len(src), len(want)))
        data.extend(src)
        data.extend(want)
        count += 1
    result = run(args, """import std/unicode as u
import std/io

""" + compare + """
main()!read|badutf8|write uses io alloc:
 buf=io.read_stdin()?
 s=buf.as_str()
 i=0
 while i<s.len:
  tail=s[i..]
  if tail.len<2: break
  n=tail[0] as uint;m=tail[1] as uint
  k=2+n;end=k+m
  if end>tail.len: break
  if !matches(tail[2..k],tail[k..end])?: break
  i+=end
 io.write_stdout(f"{i}")?
""", data)
    i = int(result)
    if i != len(data):
        raise ValueError(f"{name} mismatch for {data[i+2:i+2+data[i]].hex()}")
    print(f"{name} matched {count} cases")


def folds(ucd):
    mapping = {}
    for cp, _, fields in records(ucd, "CaseFolding"):
        if fields[0] in ("C", "F"):
            mapping[cp] = sequence(fields[1])

    for cp, folded in mapping.items():
        src = chr(cp).encode()
        yield src, b"+" + folded
        yield src, b"-" + folded[:-1]
        # A range that includes a neighbour by mistake can still pass every positive mapping.
        for other in (cp - 1, cp + 1):
            text = chr(other).encode()
            if mapping.get(other, text) != folded:
                yield src, b"-" + text


def check_fold(args):
    check_vectors(args, "Default case folding", folds(args.ucd), """matches(a,b str) bool!badutf8:
 equal=b[0]=='+'
 b=b[1..]
 u.case_fold_eq(a,b)==equal&&u.case_fold_eq(b,a)==equal
""")


def normalizations(ucd):
    part1 = set()
    for line in ucd.read("NormalizationTest.txt").decode().splitlines():
        line = line.partition("#")[0].strip()
        if not line:
            continue
        if line.startswith("@"):
            part = line
            continue
        a, b, c, d, e = map(sequence, line.split(";")[:5])
        if part == "@Part1":
            part1.add(ord(a.decode()))
        # UAX #15 requires NFC(c1..c3) = c2 and NFC(c4..c5) = c4.
        for src in (a, b, c):
            yield src, b
        for src in (d, e):
            yield src, d
    for cp in range(0x110000):
        if not 0xd800 <= cp <= 0xdfff and cp not in part1:
            s = chr(cp).encode()
            yield s, s


def check_nfc(args):
    check_vectors(args, "NFC", normalizations(args.ucd), """matches(src,want str) bool!badutf8 uses alloc:
 got=u.nfc(src)?
 got.as_str()==want
""")


def clusters(ucd):
    for line in ucd.read("auxiliary/GraphemeBreakTest.txt").decode().splitlines():
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        text, ends = bytearray(), bytearray()
        for cp, boundary in zip(fields[1::2], fields[2::2]):
            text.extend(sequence(cp))
            if boundary == "÷":
                ends.append(len(text))
        yield text, ends


def check_graphemes(args):
    check_vectors(args, "Extended grapheme breaks", clusters(args.ucd), """matches(s,ends str) bool!badutf8:
 i=0
 for end in ends:
  start=i
  part=u.next_grapheme(s,&i)? else return false
  if i!=end||part!=s[start..i]: return false
 i==s.len&&u.next_grapheme(s,&i)?==none&&i==s.len
""")


if __name__ == "__main__":
    args = arguments(__doc__, verify=True)
    check_properties(args)
    check_case(args)
    check_fold(args)
    check_nfc(args)
    check_graphemes(args)
