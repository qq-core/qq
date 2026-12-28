"""Check literal prose in compiler diagnostics and adjacent message bindings."""

from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DELIMITERS = {"(": ")", "[": "]", "{": "}"}
TOKENS = r"""
    (?P<raw>(?<!\w)(?:br|cr|r)(?P<hashes>\#{0,255})"(?P<raw_text>.*?)"(?P=hashes))
  | (?P<string>"(?P<string_text>(?:\\.|[^"\\])*)")
  | (?P<char>'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}|.)|[^'\\\n])')
  | (?P<name>[a-zA-Z_][a-zA-Z0-9_]*)
  | (?P<symbol>[\[\]{}()!.;,])
"""
LEXER = {
    ".rs": re.compile(r"(?P<line>//[^\n]*)|(?P<block>/\*)|" + TOKENS, re.S | re.X),
    ".qq": re.compile(r"(?P<line>\#[^\n]*|//[^\n]*)|" + TOKENS, re.S | re.X),
}
BLOCK_DELIMITER = re.compile(r"/\*|\*/")
ASSIGN = {
    ".rs": re.compile(r"([ \t]*)let (?:mut )?([_a-zA-Z]\w*)\s*=(?!=)"),
    ".qq": re.compile(r"([ \t]*)([_a-zA-Z]\w*)\s*=(?!=)"),
}
INDENT = re.compile(r"[ \t]*")
RUST_REPORTERS = frozenset({"error", "warn", "error_fix", "suggest", "push_suggest_raw", "mono_error", "emit_error"})
QQ_REPORTERS = frozenset({"err_at", "err_code", "err_fix_at", "err_here", "warn_at", "warn_code", "eprintln"})
TYPED_REPORTER = re.compile(r"emit_[ew][0-9]{3}\Z")
CODE = re.compile(r"""`[^`\n]*`|\\?(['"])\s*;\s*\\?\1|&(?:[a-zA-Z]+|\#[0-9]+);""")


def lex(source, suffix):
    lexer = LEXER[suffix]
    pos = 0
    while (token := lexer.search(source, pos)) is not None:
        pos = token.end()
        if token.lastgroup == "block":
            depth = 1
            for marker in BLOCK_DELIMITER.finditer(source, pos):
                depth += 1 if marker[0] == "/*" else -1
                if not depth:
                    pos = marker.end()
                    break
            else:
                return
        elif token.lastgroup != "line":
            yield token


def is_reporter(previous, suffix):
    marker, name = previous
    if TYPED_REPORTER.fullmatch(name):
        return True
    if suffix == ".qq":
        return name in QQ_REPORTERS
    return (marker == "." and name in RUST_REPORTERS) or previous == ("eprintln", "!")


def has_prose_semicolon(token):
    text = token["raw_text"] if token.lastgroup == "raw" else token["string_text"]
    return ";" in CODE.sub("", text)


def adjacent_binding(source, suffix, call_start):
    """Name the preceding single-line binding if its literal has bad prose."""
    start = source.rfind("\n", 0, call_start) + 1
    if not start:
        return None
    before = source.rfind("\n", 0, start - 1) + 1
    line = source[before:start - 1]
    assignment = ASSIGN[suffix].match(line)
    if not assignment or assignment[1] != INDENT.match(source, start)[0]:
        return None
    for token in lex(line[assignment.end():], suffix):
        if token[0] == ";":
            break
        if token.lastgroup in ("string", "raw") and has_prose_semicolon(token):
            return assignment[2], before
    return None


def issue_lines(source, suffix):
    offsets = set()
    stack = []
    sinks = []
    previous = ("", "")
    for token in lex(source, suffix):
        kind, value = token.lastgroup, token[0]
        if kind in ("string", "raw"):
            if sinks and has_prose_semicolon(token):
                offsets.add(token.start())
            value = ""
        elif value in DELIMITERS:
            report = value == "(" and is_reporter(previous, suffix)
            stack.append((DELIMITERS[value], report))
            if report:
                sinks.append(adjacent_binding(source, suffix, token.start()))
        elif stack and stack[-1][0] == value:
            _, report = stack.pop()
            if report:
                sinks.pop()
        elif kind == "name":
            offsets.update(offset for name, offset in filter(None, sinks) if value == name)
        previous = (previous[-1], value)
    return sorted({source.count("\n", 0, pos) + 1 for pos in offsets})


def verify_checker():
    rust = """
/* outer /* nested */ d.error("inert; fixture"); */
let program = "int x; int y";
let msg = format!("Missing argument; add a type annotation for {}", name);
d.error("E116", span, msg);
let syntax = "int x; int y";
d.error("E117", span, r#"Write `a; b` or ';' here"#);
d.warn("E119", span, "Expected a value; the branch is empty");
d.error("E120", span, "Quoted \\"text; another clause\\" remains prose");
"""
    qq = """
# err_at(ctx,fi,ln,col,"comment; no diagnostic")
x="int x; int y"
err_code(ctx,"E123",fi,ln,col,join3("This value is moved; ",name," is needed"))
msg=pool.join3(p,"Missing argument '",name,"'; add a type annotation")
err_code(ctx,"E116",fi,ln,col,msg)
syntax="int x; int y"
err_code(ctx,"E117",fi,ln,col,"Write `a; b` or ';' here")
"""
    for source, suffix, expected in ((rust, ".rs", [4, 8, 9]), (qq, ".qq", [4, 5])):
        actual = issue_lines(source, suffix)
        if actual != expected:
            raise AssertionError((suffix, actual, expected))


def main():
    verify_checker()
    tracked = subprocess.check_output(
        ["git", "-C", ROOT, "ls-files", "-z", "--", "src/*.rs", "selfhost/*.qq"]
    )
    paths = [Path(path.decode("utf-8")) for path in tracked.split(b"\0") if path]
    if not paths:
        raise RuntimeError("No tracked compiler source files")
    count = 0
    for path in paths:
        source = (ROOT / path).read_text(encoding="utf-8")
        for line in issue_lines(source, path.suffix):
            print(f"{path.as_posix()}:{line}: diagnostic prose contains a semicolon")
            count += 1
    print(f"Checked {len(paths)} compiler source files. Diagnostic issues={count}.")
    return int(bool(count))


if __name__ == "__main__":
    raise SystemExit(main())
