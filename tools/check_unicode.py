"""Check the public Unicode API on every code point using the pinned UCD.zip and a local qq compiler."""

import os
import subprocess
import tempfile
from pathlib import Path

from unicode_data import ROOT, arguments, records
from unicode_properties import CATEGORIES


def run(args, source):
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "unicode_check.qq"
        path.write_text(source, encoding="utf-8")
        os.environ["QQ_STD"] = str(ROOT / "std")
        return subprocess.check_output([args.qq, "run", "--release", "-t", args.target, path])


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


if __name__ == "__main__":
    check_properties(arguments(__doc__, verify=True))
