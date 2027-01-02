"""Direct arm64 dylib search with host-independent target fixtures."""
from struct import pack, pack_into
import subprocess

from direct_host import verified_artifact

ARM = 0x0100000C
SYSTEM = "/usr/lib/libSystem.B.dylib"
CLIENT = """extern orchard_score() i32
extern ledger_score() i32
extern abs(x i32) i32
extern sqlite3_libversion_number() i32

main() int uses mem:
 if sqlite3_libversion_number()<3000000: return 1
 (abs(orchard_score())+ledger_score()!=42) as int
"""


def dylib(path, symbol, install, *, old=False, cpu=ARM, code=True, fat=False, identity=1,
          weak=False, umbrella=False, extra=(), split=False, split_id=False):
    """Build a directory with one trie edge and separate instruction and export ranges."""
    text = 0x4000
    start = 0x2000 if split_id else 0x400
    name = install.encode() + b"\0"
    size = (24 + len(name) + 7) & ~7
    commands = [
        pack("<6I", 13, size, 24, 0, 0x30201, 0x20000) + name.ljust(size - 24, b"\0"),
        pack("<IIQQ", 27, 24, identity, 1),
        pack("<6I", 50, 24, 1, 0xB0000, 0xB0000, 0),
        pack("<II16s4Q4I", 25, 152, b"__TEXT", 0, text, 0, text, 5, 5, 1, 0)
        + pack("<16s16sQQ8I", b"__text", b"__TEXT", start, 4, start, 2, 0, 0, 0x80000400, 0, 0, 0),
    ]
    if split_id:
        # Put the install name at slice offset 4112, spanning the first command window.
        commands.insert(0, pack("<III4044s", 0x8000001C, 4056, 12, b"@loader_path/Frameworks"))
    commands.extend(extra)
    if umbrella:
        commands.append(pack("<6I24s", 0x8000001F, 48, 24, 0, 0, 0, b"@rpath/libleaf.dylib"))
    edge = b"_" + symbol.encode() + b"\0"
    address = start if code else start + 4
    # Place the terminal length at byte 4095 and its payload on the next page.
    offset = b"\xff\x1f" if split else bytes([len(edge) + 3])
    trie = b"\0\1" + edge + offset
    if split:
        trie = trie.ljust(4095, b"\0")
    trie += bytes([3, 4 if weak else 0, 128 | (address & 127), address >> 7, 0])
    commands.append(pack("<II16s4Q4I", 25, 72, b"__LINKEDIT", text, text, text, len(trie), 1, 1, 0, 0))
    if old:
        commands.append(pack("<12I", 0x80000022, 48, *([0] * 8), text, len(trie)))
    else:
        commands.append(pack("<4I", 0x80000033, 16, text, len(trie)))
    table = b"".join(commands)
    image = bytearray(text + len(trie))
    pack_into("<8I", image, 0, 0xFEEDFACF, cpu, 0, 6, len(commands), len(table), 0x85, 0)
    image[32:32 + len(table)] = table
    pack_into("<I", image, start, 0xD65F03C0)
    image[text:] = trie
    if fat:
        header = pack(">6IQ", 0xCAFEBABF, 1, cpu, 0, 0, text, len(image)) + pack(">II", 14, 0)
        image = header.ljust(text, b"\0") + image
    path.write_bytes(image)


def check_search(qq, work, tools, inspect, verify):
    early, later = work / "early", work / "dylibs"
    for directory in (early, later):
        directory.mkdir(parents=True)
    source = work / "main.qq"
    source.write_text(CLIENT)
    first, second = early / "liborchard.dylib", later / "libledger.dylib"
    orchard, ledger = "@rpath/liborchard.3.dylib", "/opt/ledger/libledger.2.dylib"
    dylib(first, "orchard_score", orchard, cpu=0x01000007)
    dylib(later / first.name, "orchard_score", orchard, old=True, fat=True)
    dylib(second, "ledger_score", ledger)
    libs = ["-lorchard", "-lsqlite3", "-lledger", "-lc"]
    options = ["-L", early, f"-L{later}", *libs]
    paths = [SYSTEM, "@executable_path/liborchard.3.dylib", "/usr/lib/libsqlite3.dylib", ledger]
    slots = {"_orchard_score": 2, "_sqlite3_libversion_number": 3, "_ledger_score": 4, "_abs": 1}

    def build(label, flags, *, error=None, release=False):
        image = work / label
        receipt = work / (label + ".json")
        args = [qq, "build", "-t", "aarch64", "--strict-borrows", "--verify-output",
                "--receipt", receipt, "-o", image, source, *flags]
        if release:
            args.append("--release")
        run = subprocess.run(args, cwd=work, env=tools, capture_output=True, timeout=30)
        if error:
            if not run.returncode or error.encode() not in run.stderr or image.exists() or receipt.exists():
                raise RuntimeError((label, run.returncode, run.stderr))
            return
        if run.returncode:
            raise RuntimeError((label, run.stderr))
        verified_artifact(receipt.read_bytes(), image, "aarch64", release)
        data = image.read_bytes()
        actual, imports, _ = inspect(data)
        if actual != paths or any(imports.get(name) != ordinal for name, ordinal in slots.items()):
            raise RuntimeError((label, actual, imports))
        return data

    original = build("thin-and-fat", options)
    library = later / first.name
    dylib(library, "orchard_score", orchard, old=True, fat=True, split_id=True)
    if original != build("split-install-name", options):
        raise RuntimeError("moving the install name across command windows changed the client")
    dylib(library, "orchard_score", orchard, old=True, fat=True, split=True)
    if original != build("split-terminal", options):
        raise RuntimeError("moving an export across pages changed the client")
    # The final address byte is readable but lies beyond the shortened terminal.
    short = bytearray(library.read_bytes())
    short[-5] = 2
    library.write_bytes(short)
    build("short-terminal", options, error="invalid macOS dylib")
    dylib(library, "orchard_score", orchard, old=True, fat=True)
    direct = build("explicit", options + ["-lliborchard.dylib"], release=True)
    manifest = work / "qq.toml"
    manifest.write_text('name="direct"\nversion="1.0.0"\n[link]\nsearch=["early","dylibs"]\n'
                        'libs=["orchard","sqlite3","ledger","c"]\n')
    if direct != build("manifest", [], release=True):
        raise RuntimeError("CLI and package dylib resolution differ")
    # Two filenames share one install identity. Repeating the alias through the
    # manifest must keep the imports on their original library ordinals.
    alias = later / "libharvest.dylib"
    dylib(alias, "orchard_score", orchard)
    manifest.write_text('name="direct"\nversion="1.0.0"\n[link]\nlibs=["libharvest.dylib","harvest"]\n')
    if direct != build("install-alias", [*options, "-lharvest"], release=True):
        raise RuntimeError("a repeated install alias changed the client")
    manifest.unlink()
    build("wrong-arch", ["-L", early, *libs], error="expected an arm64 macOS dylib")
    build("missing", [*options, "-lunknown"], error="dylib not found")
    # A sibling with a required @rpath dependency inherits the executable's run path.
    sibling = pack("<III20s", 0x8000001C, 32, 12, b"@executable_path")
    required = pack("<6I24s", 12, 48, 24, 0, 0, 0, b"@rpath/libleaf.6.dylib")
    dylib(first, "orchard_score", orchard, extra=[required, required])
    data = build("inherited", options)
    if data.count(sibling) != 1 or sibling in original:
        raise RuntimeError("expected a single run path for the indirect dependency")
    pos = data.index(sibling)
    verify(data, {"run-offset": (pos + 8, 4), "run-name": (pos + 12, 1), "run-padding": (pos + 31, 1)})
    local = pack("<III20s", 0x8000001C, 32, 12, b"@loader_path/")
    other = pack("<III28s", 0x8000001C, 40, 12, b"@loader_path/Frameworks")
    for i, (commands, expected) in enumerate((
        ([required, sibling], original), ([local, required, other], original),
        ([required, other], data), ([other, required], data),
    )):
        dylib(first, "orchard_score", orchard, extra=commands)
        if build(f"provider-path-{i}", options) != expected:
            raise RuntimeError(f"incorrect run path fallback for provider {i}")
    for i, bad in enumerate((pack("<III20s", 0x8000001C, 32, 8, b"@loader_path"), sibling[:12] + b"x" * 20)):
        dylib(first, "orchard_score", orchard, extra=[required, bad])
        build(f"bad-path-{i}", options, error="invalid macOS dylib")
    dylib(first, "orchard_score", orchard, extra=[pack("<I", 0x80000018) + required[4:]])
    if build("optional", options) != original:
        raise RuntimeError("weak dependency introduced a run path")
    dylib(first, "orchard_score", orchard)
    dylib(second, "ledger_score", ledger, extra=[required])
    if build("absolute", options) != original:
        raise RuntimeError("absolute provider introduced a sibling run path")
    dylib(second, "ledger_score", "@rpath/libleaf.6.dylib")
    paths[-1] = "@executable_path/libleaf.6.dylib"
    dylib(first, "orchard_score", orchard, extra=[required])
    if sibling in build("direct-load", options):
        raise RuntimeError("already loaded dependency introduced a run path")
    paths[-1] = ledger
    dylib(first, "orchard_score", orchard)
    dylib(second, "ledger_score", ledger, code=False)
    build("data", options, error="data export 'ledger_score'")
    dylib(second, "ledger_score", ledger, weak=True)
    build("weak", options, error="weak definition 'ledger_score'")
    dylib(second, "ledger_private", ledger, umbrella=True)
    build("umbrella", options, error="umbrella reexports")
    dylib(second, "orchard_score", ledger)
    build("ambiguous", options, error="more than one searched dylib provider")
    dylib(second, "ledger_score", orchard, identity=2)
    build("conflict", options, error="conflicting macOS dylib install name")
    dylib(second, "ledger_score", "@rpath/../libledger.dylib")
    build("path", options, error="invalid macOS dylib install name")
    dylib(second, "ledger_score", ledger)
    # Search can select a callable SQLite companion with several siblings.
    source.write_text('extern "sqlite3_version" sibling() i32\nmain() int uses mem: sibling() as int\n')
    dylib(first, "sqlite3_version", orchard)
    slots = {"_sqlite3_version": 2}
    build("sqlite-companion", options)
    dylib(first, "orchard_score_extra", orchard)
    build("missing-companion", options, error="symbol 'sqlite3_version' is missing")
    source.write_text("extern orchard_score() i32\nmain() int uses mem: orchard_score() as int\n")
    build("missing-symbol", options[:-1], error="symbol 'orchard_score' is missing")
    # The first matching architecture must supply a complete, mapped export trie.
    first.write_bytes(first.read_bytes()[:-1])
    build("truncated", options, error="invalid macOS dylib")

    # A terminal can have children. Place its child label across a page,
    # then introduce a longer sibling that takes precedence at the root.
    source.write_text("extern book() i32\nextern booklet() i32\nmain() int uses mem: (book()+booklet()) as int\n")
    slots = {"_book": 2, "_booklet": 2}
    paths = [SYSTEM, "@executable_path/liborchard.3.dylib"]
    dylib(first, "book", orchard, split=True)
    image = bytearray(first.read_bytes())
    trie = memoryview(image)[0x4000:]
    code = bytes(trie[-5:-1])
    trie[32:37] = code + b"\0"
    # Node at 4090 has an ordinary terminal and one edge back to byte 32.
    trie[4090:] = code + b"\1let\0\x20"
    parent = b"_book\0\xfa\x1f"
    trie[:2 + len(parent)] = b"\0\1" + parent
    first.write_bytes(image)
    build("parent-and-child", options[:-3])
    trie[48:53] = bytes([code[0], 4]) + code[2:] + b"\0"
    root = b"\0\2_booklet\0\x30" + parent
    trie[:len(root)] = root
    first.write_bytes(image)
    build("earlier-sibling", options[:-3], error="weak definition 'booklet'")

    # A miss under _book for _bookland cannot rule out _booklet.
    # The earlier root edge takes precedence over the shared prefix.
    source.write_text("extern bookland() i32\nextern booklet() i32\n"
                      "main() int uses mem: (bookland()+booklet()) as int\n")
    dylib(second, "bookland", ledger)
    trie[4095:4098] = b"end"
    first.write_bytes(image)
    build("miss-before-sibling", [*options[:-3], "-lledger"], error="weak definition 'booklet'")
