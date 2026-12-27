"""Shared helpers for the Unicode 17.0.0 table generators. No network access is needed."""

import argparse
import hashlib
import io
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "https://www.unicode.org/Public/17.0.0/ucd/UCD.zip"
DIGEST = "2066d1909b2ea93916ce092da1c0ee4808ea3ef8407c94b4f14f5b7eb263d28e"


def arguments(description, *, verify=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("archive", type=Path, help=f"local copy of {SOURCE}")
    if verify:
        parser.add_argument("--qq", default="qq", help="compiler executable")
        parser.add_argument("--target", default="native", help="qq run target")
    else:
        parser.add_argument("--write", action="store_true", help="regenerate tables instead of checking them")
    args = parser.parse_args()
    data = args.archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != DIGEST:
        parser.error(f"expected Unicode 17.0.0 from {SOURCE}")
    args.ucd = ZipFile(io.BytesIO(data))
    return args


def records(ucd, name):
    """Yield inclusive ranges and the remaining fields of a UCD text file."""
    for line in ucd.read(name + ".txt").decode().splitlines():
        line = line.partition("#")[0].strip()
        if line:
            span, *fields = map(str.strip, line.split(";"))
            lo, _, hi = span.partition("..")
            yield int(lo, 16), int(hi or lo, 16), fields


def unique(items, width):
    """Return the block number of each item group and the concatenated distinct blocks."""
    index, blocks = [], {}
    for start in range(0, len(items), width):
        block = tuple(items[start:start + width])
        index.append(blocks.setdefault(block, len(blocks)))
    return index, [n for block in blocks for n in block]


def array(name, ty, values, pkg=False):
    out = [("pkg " if pkg else "") + f"const {name} {ty}[_]=["]
    line = " "
    for n in values:
        text = f"{n},"
        if len(line) + len(text) > 120:
            out.append(line)
            line = " "
        line += text
    return "\n".join([*out, line[:-1], "]", ""])


def emit(args, module, body):
    path = ROOT / "std" / (module + ".qq")
    text = "// Generated from Unicode 17.0.0. See _unicode_props.qq for the Unicode data licence.\n" + body
    if any(len(s) > 120 for s in text.splitlines()) or len(text.splitlines()) > 500:
        raise SystemExit(f"{path.name} exceeds 120 columns or 500 lines")
    if args.write:
        path.write_bytes(text.encode())
    elif path.read_text(encoding="utf-8") != text:
        raise SystemExit(f"{path.name} differs from Unicode 17.0.0")
