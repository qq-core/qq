"""Check compiler test reports and verify MIR host drivers."""
from collections import Counter
import os
import re
from time import monotonic

from direct_host import source_facts, verified_artifact
from seed_fixture import ROOT
from torture_output import run_cmd
from verify_receipts import check_test_report

PILOT = "selfhost/mir"

# sigs omits tests. Count their titles independently so a lost result cannot hide
# behind consistent totals. Skip literals and comments, including nested quotes
# inside interpolated expressions.
_TOKEN = re.compile(
    rb'''//[^\n]*|'(?:\\.|[^'\\\n])+'|test[ \t]*"(?P<name>(?:[^"\\\r\n]|\\.)*)"'''
    # A raw title or literal ends at the first quote followed by its opening hash count.
    rb'|(?P<raw_test>test[ \t]+)?r(?P<hashes>#*)"(?P<raw>(?s:.*?))"(?P=hashes)'
    rb'|(?P<fmt>f")|"(?:[^"\\\r\n]|\\.)*"'
    # Identifiers consume their digits, decimals stop before the next keyword.
    rb'|[A-Za-z_]\w*|[0-9][0-9_]*(?:\.[0-9][0-9_]*)?(?:[eE][+-]?[0-9][0-9_]*)?'
)


# Only an unpaired opening brace starts an expression in format text. Inside
# the expression, ignore braces in comments and literals as in lex_source.qq.
_FORMAT = re.compile(rb'\\.|\{\{?|["\r\n]', re.S)
_INTERPOLATION = re.compile(
    rb'//[^\n]*|(?<!\w)r(?P<raw>\\?").*?(?P=raw)|(?<!\w)f(?P<fmt>\\?")'
    rb'''|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\\"(?:[^\\]|\\[^"])*\\"|[{}]''',
    re.S,
)


def _after_format(text, i):
    # Each level ends with its own quote delimiter or a matching closing brace.
    ends = [b'"']
    while ends:
        end = ends[-1]
        pattern = _INTERPOLATION if end == b"}" else _FORMAT
        match = pattern.search(text, i)
        if not match:
            return len(text)
        i = match.end()
        if match[0] == b"{":
            ends.append(b"}")
        elif match[0] in (end, b"\r", b"\n"):
            ends.pop()
        elif end == b"}" and match["fmt"]:
            ends.append(match["fmt"])
    return i


def json_label(raw):
    # sigs.push_jstr keeps UTF-8 spans and escapes each invalid byte as \u00xx.
    text = raw.decode("utf-8", "surrogateescape")
    if text.isascii():
        return text
    return re.sub("[\udc80-\udcff]", lambda m: chr(ord(m[0]) - 0xdc00), text)


def json_path(path):
    return json_label(os.fsencode(path))


def case_names(source, *, stage0=False, titles=None):
    text = source.read_bytes()
    if b"test" not in text:
        return
    # qq strings encode individual bytes. In particular \0 never consumes a following digit.
    escapes = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"v": b"\v", b"f": b"\f", b"0": b"\0"}

    def unescape(match):
        code = match[1]
        return bytes([int(code[1:], 16)]) if len(code) == 3 else escapes.get(code, code)

    start = 0
    while match := _TOKEN.search(text, start):
        start = match.end()
        if match["fmt"]:
            start = _after_format(text, start)
        elif match["name"] is not None or match["raw_test"]:
            title = match["raw"]
            if title is None:
                title = re.sub(rb"\\(x[\da-fA-F]{2}|.)", unescape, match["name"])
            label = json_label(title)
            if titles is not None:
                titles.append((label, title))
            # Stage 0 replaces invalid UTF-8. Selfhost encodes each invalid byte separately.
            yield title.decode(errors="replace") if stage0 else label


def declared_tests(source, *, titles=None):
    return Counter(case_names(source, titles=titles))


def check_tests(raw, files, target, *, verify_output, release=True):
    stage0 = target == "interp"
    expected = Counter()
    for source in files:
        path = json_path(source)
        expected.update((path, name) for name in case_names(ROOT / source, stage0=stage0))
    # A combined report cannot distinguish two files that have the same JSON spelling.
    if not expected or len({path for path, _ in expected}) != len(files):
        raise ValueError(f"missing tests or ambiguous filenames in {files}")
    return check_test_report(raw, expected, target, verify=verify_output, release=release, label="qq test")


def run_tests(compiler, target, files, *flags, verify_output=False, release=True, timeout=90, env=None):
    if not files or len({(ROOT / p).resolve() for p in files}) != len(files):
        raise ValueError(f"expected distinct test files: {files}")
    # Siblings may share a driver. Request independent receipts under one deadline.
    deadline = monotonic() + timeout
    profile = ("--release",) if release else ()
    verification = ("--verify-output",) if verify_output else ()
    cmd = compiler, "test", "--json", *profile, *flags, *verification, "-t", target
    groups = ([p] for p in files) if verify_output else [files]
    count = 0
    for group in groups:
        raw = run(*cmd, *group, timeout=deadline - monotonic(), env=env)
        count += check_tests(raw, group, target, verify_output=verify_output, release=release)
    return count


def run(*cmd, status=0, timeout=90, env=None):
    rc, out, err, expired = run_cmd([str(x) for x in cmd], timeout, ROOT, env)
    if expired or rc != status or err:
        raise ValueError(f"{cmd} exit={rc} expired={expired}\n{out}{err}")
    return out


def build_host_driver(qq, output, *sources):
    target = "x86_64-linux"
    receipt = run(qq, "build", "--release", "--verify-output", "--receipt", "-", "-t", target,
                  "-o", output, *sources)
    verified_artifact(receipt, output, target, release=True)


def build_x64(qq, source, direct, mir, stripped=None, *, release=True, indirect=0):
    """Verify a direct build and its MIR variants, returning selection counts in that order."""
    target = "x86_64-linux"
    profile = ("--release",) if release else ()
    facts = None

    def build(output, *flags):
        nonlocal facts
        cmd = [qq, "build", *profile, "-t", target, "--verify-output", "--receipt", "-", "--timings", *flags,
               "-o", output, source]
        rc, raw, err, expired = run_cmd(list(map(str, cmd)), 90, ROOT)
        reports = [line for line in err.splitlines() if not line.startswith("timings: ")]
        if rc or expired or ("--mir" not in flags and reports):
            raise ValueError(f"{output} build exit={rc} timeout={expired}\n{raw}{err}")
        proof = verified_artifact(raw, output, target, release)
        facts = source_facts(proof, facts, source, target)
        if proof["verified_indirect_calls"] < indirect:
            raise ValueError(f"{output} expected at least {indirect} verified indirect calls")
        if "--mir" not in flags:
            return 0, raw
        match = re.fullmatch(r"mir: (0|[1-9][0-9]*) functions?", reports[0]) if len(reports) == 1 else None
        if not match:
            raise ValueError(f"{output} expected one MIR selection count\n{err}")
        return int(match[1]), raw

    _, baseline = build(direct)
    counts = [0]
    for output, flags in ((mir, ()), (stripped, ("--strip-traps",))):
        if output is None:
            continue
        selected, raw = build(output, "--mir", *flags)
        counts.append(selected)
        if not selected:
            if flags:
                direct = output.with_name(f"direct-{output.name}")
                _, baseline = build(direct, *flags)
            if raw != baseline or output.read_bytes() != direct.read_bytes():
                raise ValueError(f"{output} changed the direct fallback image or receipt")
    return counts
