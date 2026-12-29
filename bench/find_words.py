"""Check lexical SDK search and exact call spelling in both search paths."""
import json
import os
from pathlib import Path
import subprocess

from query_session import session


def check_hits(query, terms, name, want):
    request = f"find {terms}"
    live = query(request)
    cold = query(request, fresh=True)
    rows = live["out"]
    if live != cold or [name(row) for row in rows] != want:
        raise AssertionError((terms, live, cold, want))
    return rows


def find_cli(exe, wd, sdk, query):
    result = subprocess.run([exe, "find", "--all", "--json", query], cwd=wd,
                            env=dict(os.environ, QQ_STD=str(sdk)), capture_output=True, timeout=8)
    if result.returncode != 0 or result.stderr:
        raise AssertionError(result)
    return json.loads(result.stdout)


def check_batch(exe, wd, sdk, expected):
    got = find_cli(exe, wd, sdk, ",".join(expected))
    if got != [{"query": terms, "hits": hits} for terms, hits in expected.items()]:
        raise AssertionError((got, expected))


def check_module_doc_matches(exe, wd):
    sdk = Path(__file__).resolve().parents[1] / "std"
    with session(exe, wd, std=sdk) as query:
        for terms, limit in (("atomic file", 1), ("file", 20)):
            request = f"find {terms}"
            live = query(request)
            cold = query(request, fresh=True)
            row = next((r for r in live["out"][:limit]
                        if (r["mod"], r["name"]) == ("fs", "AtomicFile")), None)
            if live != cold or row is None or "file" not in row.get("context", "").lower():
                raise AssertionError((terms, live, cold))


def check_words(exe, wd):
    check_module_doc_matches(exe, wd)
    sdk = wd / "words"
    sdk.mkdir()
    (sdk / "packet.qq").write_text("""/// Read a raw stream.
raw() uint: 0
/// Read a packet stream.
read() uint: 1
struct Buf: n uint
send(src str, dst *Buf) uint: src.len
destination() uint: 0
other(outcome str) str: outcome
/// Read a string viewer.
inspect() str: ""
/// Read a string as a string view.
borrow() str: ""
""")
    (sdk / "data_view.qq").write_text('/// Read one string.\nraw_value() str: ""\n')
    (sdk / "packet_io.qq").write_text("/// Stream 雪 with packet_io.write.\nwrite(out *uint) uint: *out\n")
    (sdk / "packet_io_other.qq").write_text(
        "/// Similar to packet_io.write and absent_module.write.\nstore() uint: 0\n"
    )
    (sdk / "archive.qq").write_text("open() uint: 0\n")
    (sdk / "a_local.qq").write_text("""/// An archive stored locally.
struct LocalArchive: fd uint
LocalArchive.load(key str = "hiddenCipher") uint: fd
LocalArchive.open() uint: fd
struct RPCClient: fd uint
RPCClient.fetch() uint: fd
struct Http2Socket: fd uint
Http2Socket.receive(socket_flags uint=0) uint: fd+socket_flags
Http2Socket.send() uint: fd
struct Fastlocalarchive: fd uint
Fastlocalarchive.load() uint: fd
/// Reads a highResolution counter.
meter() uint: 0
""")

    cases = {
        "packet stream": ["read", "write", "raw"],
        "STRING view": ["borrow", "raw_value", "inspect"],
        "view string": ["raw_value", "inspect", "borrow"],
        "packet_io.write": ["write", "store"],
        "std/packet_io": ["write"],
        "std/packet_i": [],
        "std/packet_io.qq write": ["write"],
        "STD/packet_io.write": ["write"],
        "std/packet_io.write()": ["write"],
        "std/absent_module.write": [],
        "iO 雪": ["write"],
        "destination": ["destination", "send", "write"],
        "SOURCE destination buffer": ["send"],
        "destination missing": [],
        "archive load": ["LocalArchive.load"],
        "client fetch": ["RPCClient.fetch"],
        "socket receive": ["Http2Socket.receive"],
        # Repeating a component in docs or a parameter must preserve declaration order.
        "archive": ["open", "LocalArchive", "LocalArchive.fd", "LocalArchive.load", "LocalArchive.open"],
        "archive.op": ["open"],
        "std/archive.op": ["open"],
        "socket": ["Http2Socket", "Http2Socket.fd", "Http2Socket.receive", "Http2Socket.send"],
        "std/a_local.LocalArchive.load()": ["LocalArchive.load"],
        "std/Archive.load": [],
        "cipher load": [],
        "resolution meter": [],
    }
    with session(exe, wd, std=sdk) as query:
        expected = {terms: check_hits(query, terms, lambda row: row["name"], want)
                    for terms, want in cases.items()}
    check_batch(exe, wd, sdk, expected)
    for terms in ("std/packet_io.qq write", "std/absent_module.write"):
        rows = find_cli(exe, wd, sdk, terms)
        if rows != expected[terms]:
            raise AssertionError((terms, rows, expected[terms]))


def check_calls(exe, wd):
    sdk = wd / "calls"
    sdk.mkdir()
    (sdk / "a.qq").write_text(
        "struct Buf: n uint\n"
        "Buf.take() uint: 0\n"
        "take() uint: 1\n"
        "take_more() uint: 2\n"
        "struct Take: n uint\n"
        "/// Literal () and .take() and b.Buf.take() are documentation examples.\n"
        "unrelated() uint: 3\n"
    )
    (sdk / "b.qq").write_text(
        "struct Buf: n uint\n"
        "/// Repeat extraction.\n"
        "Buf.take(n uint) uint: n\n"
    )

    (sdk / "render.qq").write_text(
        "struct Render: n uint\nRender.draw() uint: 4\ndraw() uint: 5\n"
    )

    def name(row):
        return f"{row['mod']}.{row['name']}"

    methods = ["a.Buf.take", "b.Buf.take"]
    cases = {
        "std/take": ["a.Buf.take", "a.take", "b.Buf.take", "a.Take"],
        "std/take.qq": [],
        "std/tak": [],
        "std/take repeat": ["b.Buf.take"],
        ".take()": methods,
        "take()": ["a.Buf.take", "a.take", "b.Buf.take"],
        "Buf.take()": methods,
        "STD/b.Buf.take()": ["b.Buf.take"],
        "std/Buf.take()": [],
        "std/render.draw()": ["render.draw"],
        "Render.draw()": ["render.Render.draw", "render.draw"],
        "take() repeat": ["b.Buf.take"],
        "()": ["a.unrelated"],
    }
    with session(exe, wd, std=sdk) as query:
        expected = {terms: check_hits(query, terms, name, want) for terms, want in cases.items()}
        repeated = query("find .take()")
        if repeated["out"] != expected[".take()"]:
            raise AssertionError(repeated)
        literal = query("find take")
        if literal != query("find take", fresh=True) or not (
            {"a.take_more", "a.Take", "a.unrelated"} <= {name(row) for row in literal["out"]}
        ):
            raise AssertionError(literal)
        module = sdk / "take.qq"
        module.write_text("other() uint: 2\n")
        check_hits(query, "STD/TAKE", name, ["take.other"])
        module.write_text("_private() uint: 2\n")
        check_hits(query, "std/take", name, [])
        module.unlink()
        check_hits(query, "std/take", name, cases["std/take"])
    check_batch(exe, wd, sdk, expected)
    if find_cli(exe, wd, sdk, "std/take") != expected["std/take"]:
        raise AssertionError("streamed std/take differs from the index")
