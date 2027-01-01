# SPDX-License-Identifier: Apache-2.0
"""Follow the selected SDK's public types, even in an unfinished file."""


def check_sdk_results(run, root, failures, styles):
    check_generic_cursors(run, root, failures)
    project = root / "text-results"
    project.mkdir()
    sdk = project / "text-sdk"
    sdk.mkdir()
    (sdk / "str.qq").write_text("""struct Count: len uint
struct Buf: ptr *byte,len,cap uint
Buf.take() Count: Count{len}
Buf.copy() Buf: Buf{}
Buf.close() {}
buf_new() Buf: Buf{}
trim(s str) Count: Count{s.len}
contains(s,t str) uint: s.len+t.len
to_upper(s str) str: s
buf_from(s str) Count: Count{s.len}
""", encoding="utf-8")
    source = """import std/str as words
size(s str) uint:
 for _..2:
  use b=words.buf_new()
 saved=words.buf_from(s)
 saved.len+words.trim(s).len+words.contains(s,s)+words.to_upper(s).len
choose(b,c words.Buf,s str,keep bool) uint:
 selected=if keep: b.take() else: words.buf_from(s)
 other=if keep: words.buf_from(s) else: b.take()
 pair=if keep: b.take() else: c.take()
 made=if keep: words.trim(s) else: words.buf_from(s)
 copied=if keep: b.copy() else: words.buf_new()
 selected.len+other.len+pair.len+made.len+copied.len
"""
    path = project / "sample.qq"
    path.write_text(source, encoding="utf-8")
    run("check", "--no-cache", path.name, sdk=sdk, cwd=project)
    # A loop cleanup and a selector can both need a retry after checking fails.
    pending = "pending() uint: waiting().len\n"
    for sample in (source, "import waiting\n" + source, source + pending,
                   source.replace("size(s str)", pending + "size(s str)")):
        path.write_text(sample, encoding="utf-8")
        for style in styles:
            output = run("view", "--style", style, path.name, sdk=sdk, cwd=project)
            text = {"python": "byte_len(words.to_upper(s))", "js": "byteLength(words.to_upper(s))",
                    "go": "len(words.to_upper(s))"}[style]
            compact = "".join(output.split()).replace(",)", ")")
            copy = text.replace("words.to_upper(s)", "copied")
            joined = f"selected.len+other.len+pair.len+made.len+{copy}"
            for token in ("saved.len", "words.trim(s).len", "words.contains(s,s)", text, joined):
                if token not in compact:
                    failures.append(f"Expected {token} from selected text module in {style}\n{output}")


def check_generic_cursors(run, root, failures):
    sdk = root / "generic-sdk"
    sdk.mkdir()
    path = root / "generic-cursors.qq"
    sample = """import std/iter as lanes
struct Row: n uint
Row.take<U>(v U) U: v
pick<T>(xs lanes.Refs<Row>,rows const []Row,unused T) uint:
 for x in xs: return x.take<uint>(1)
 saved=lanes.refs(rows)
 for y in saved: return y.take<uint>(2)
 0
"""
    caller = "use_it(rows const []Row) uint: pick<uint>(lanes.refs(rows),rows,0)\n"
    for payload, address in (("const *E", ""), ("E", "&")):
        (sdk / "iter.qq").write_text(f"""struct Refs<T>: src const []T
Refs<E>.next() ?{payload}: none
refs<V>(src const []V) Refs<V>: Refs<V>{{=src}}
""", encoding="utf-8")
        pending = "other() uint: unfinished().len\n"
        for prefix, suffix in (("", ""), ("", caller), ("", pending), ("import missing_peer\n", caller)):
            path.write_text(prefix + sample + suffix, encoding="utf-8")
            if not prefix and suffix != pending:
                run("check", "--no-cache", path.name, sdk=sdk)
            output = run("view", "--style", "go", path.name, sdk=sdk)
            for name, value in (("x", 1), ("y", 2)):
                expected = f"qq_Row_take[uint]({address}{name}, {value})"
                if expected not in output:
                    failures.append(f"Expected {expected} for {payload} in Go\n{output}")
