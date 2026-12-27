"""Check lexical SDK search and exact call spelling in both search paths."""
import json
import os
import subprocess

from query_session import same, session


def check_words(exe, wd):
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

    with session(exe, wd, std=sdk) as query:
        def names(terms):
            return [r["name"] for r in same(query, "find " + terms)["out"]]

        assert names("packet stream") == ["read", "write", "raw"]
        assert names("STRING view") == ["borrow", "raw_value", "inspect"]
        assert names("view string") == ["raw_value", "inspect", "borrow"]
        assert names("std/packet_io.qq write") == names("STD/packet_io.write") == ["write"]
        assert names("iO 雪") == ["write"]
        assert names("destination") == ["destination", "send", "write"]
        assert names("SOURCE destination buffer") == ["send"]
        assert names("destination missing") == []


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

    def names(rows):
        return [f"{r['mod']}.{r['name']}" for r in rows]

    methods = ["a.Buf.take", "b.Buf.take"]
    cases = {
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
        expected = {}
        for term, want in cases.items():
            rows = same(query, f"find {term}", expected=expected)["out"]
            assert names(rows) == want, (term, rows)
        assert same(query, "find .take()", expected=expected)["out"] == expected["find .take()"]["out"]
        assert {"a.take_more", "a.Take", "a.unrelated"} <= set(names(same(query, "find take")["out"]))

    grouped = subprocess.run([exe, "find", "--all", "--json", ",".join(cases)], cwd=wd,
                             env=dict(os.environ, QQ_STD=str(sdk)), capture_output=True, timeout=8)
    assert grouped.returncode == 0 and not grouped.stderr, grouped
    assert json.loads(grouped.stdout) == [
        {"query": term, "hits": expected[f"find {term}"]["out"]} for term in cases
    ]
