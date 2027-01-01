"""CLI and differential checks shared by six local builds and upstream ripgrep."""
import os
import signal
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

if __package__:
    from . import fixtures
else:
    import fixtures

BYTE = ("qq", "c", "rust", "go", "zig", "blood", "rg")
REPO = ("qq", "rg")
PATTERNS = {
    "hex_escape": ("regex", r"^abc\x0d?$"),
    **fixtures.QUERIES,
    "metacharacters": ("fixed", "literal.*"),
    "anchored": ("regex", "^abc$"),
    "cr_literal": ("regex", r"^abc\r$"),
    "empty_line": ("regex", "^$"),
    "non_boundary": ("regex", r"^(\B|\\B)$"),
    "alternation": ("regex", "spin_lock|start_kernel"),
    "distinct_pairs": ("regex", "spin_lock|EXPORT_SYMBOL_GPL|literal[.]"),
    "four_pairs": ("regex", "a[?@]x|bZy|c_z"),
    "five_pairs": ("regex", "a[?@A]x|bZy|c_z"),
    "quantified_prefix": ("regex", "spin_lock?s?"),
    "interior_literal": ("regex", "[a-z]pin_locks?"),
    "scanner_split": ("regex", "[abde]z"),
    "required_after_branch": ("regex", "^([A-Z]+ )?timeout$"),
    "repeated_group": ("regex", "^(a|b)*c$"),
    "terminal": fixtures.COVERAGE_QUERY,
    "optional": ("regex", "x?"),
    "absent": ("fixed", "not present"),
    "end_boundary": ("regex", "^a+c$"),
    "pike_word": ("regex", r"\bEXPORT_SYMBOL\([a-z]{65,}\)\B$"),
}
INVALID = [
    [], ["1", "fixed"], ["1", "bad", "x"], ["1", "fixed", ""],
    ["1", "fixed", "a\nb"], ["1", "fixed", "x", "extra"],
    *[[n, "fixed", "x"] for n in ("0", "-1", "65", "2x", "18446744073709551616")],
]


def check_rejections(folder, exe, program):
    cases = [(args, None) for args in INVALID]
    cases.extend(fixtures.regex_rejections(program))
    for args, message in cases:
        p = subprocess.run([exe, *args], cwd=folder, capture_output=True, timeout=15)
        if p.returncode <= 0 or p.stdout:
            raise ValueError(f"{program} failed to reject {args!r}, exit {p.returncode}")
        if message is not None and (p.returncode != 2 or p.stderr != message):
            raise ValueError(f"{program} expected a regex diagnostic for {args!r}, exit {p.returncode}, {p.stderr!r}")
    return len(cases)


def command(exe, program, threads, mode, query):
    kind, pattern = query
    if program == "rg":
        if mode == "byte":
            flags = ["--no-ignore", "--no-unicode", "--encoding=none"]
        else:
            flags = ["--no-ignore-parent", "--no-ignore-global"]
        if kind == "fixed":
            flags.append("--fixed-strings")
        return [exe, "--no-config", "--threads", str(threads), "--color=never",
                "--with-filename", "--count", "--null", *flags, "-e", pattern, "."]
    return [exe, str(threads), kind, pattern, *(["repo"] if mode == "repo" else [])]


def compare(out, expected, label):
    actual = fixtures.parse_counts(out, prefix=b"./")
    if fixtures.canonical(actual) == expected:
        return
    wanted = fixtures.parse_counts(expected, prefix=b"")
    if actual == wanted:
        raise ValueError(f"{label} oracle paths are out of order")
    extra = sorted(actual.items() - wanted.items())[:3]
    missing = sorted(wanted.items() - actual.items())[:3]
    raise ValueError(f"{label} disagrees with the oracle, extra {extra!r}, missing {missing!r}")


def check_search(folder, exe, program, mode, case, query, expected, workers, timeout=25, memory=False):
    cmd = command(exe, program, workers, mode, query)
    if program == "rg" and case == "ignore_rules":
        cmd.insert(1, "--no-ignore-messages")
    child = dict(os.environ, GOMAXPROCS=str(workers), BLOOD_THREADS=str(workers))
    peak = None
    if memory:
        from apps.flagship import vmhwm

        p, peak = vmhwm(cmd, cwd=folder, timeout=timeout, env=child)
    else:
        p = subprocess.run(cmd, cwd=folder, capture_output=True, timeout=timeout, env=child)
    label = f"{program} {mode}/{case} workers={workers}"
    if p.returncode != int(program == "rg" and not expected) or p.stderr:
        raise ValueError(f"{label} exit {p.returncode}, {p.stderr[:240]!r}")
    compare(p.stdout, expected, label)
    return peak


def check_coverage(work, programs, tiers, *, workers=None, before_search=None):
    # Match every line so that a skipped nonempty file is observable.
    if workers is None:
        workers = min(4, len(os.sched_getaffinity(0)))
    result = {}
    for mode, names in tiers.items():
        expected = (work / f"{mode}-coverage.out").read_bytes()
        for name in names:
            if before_search is not None:
                before_search()
            check_search(work / "linux", programs[name], name, mode, "coverage",
                         fixtures.COVERAGE_QUERY, expected, workers, timeout=240)
        result[mode] = dict(programs=list(names), workers=workers)
    return result


def check_ignore_case(root, programs, name, sample, modes=("byte", "repo")):
    for mode in modes:
        counts = sample if mode == "repo" else {
            path: 1 for path in sample if not any(part.startswith(".") for part in Path(path).parts)
        }
        expected = fixtures.canonical({path.encode(): hit for path, hit in counts.items()})
        for program in REPO:
            if program in programs:
                for workers in (1, 4):
                    check_search(root, programs[program], program, mode, name, ("fixed", "spin_lock"),
                                 expected, workers)
    return 2 * len(modes)


def check_git_exclude(folder, programs):
    # Local excludes come before .gitignore and .ignore. Byte mode skips all three.
    sample = {
        "root-only.c": 0, "nested/root-only.c": 1, "root.c": 1,
        "blocked.bak": 0, "allowed.bak": 1, "nested/local.bak": 1,
        "nested/drop.c": 0, "nested/keep.c": 1, "vendor/block.c": 0,
    }
    with TemporaryDirectory(dir=folder) as scratch:
        root = Path(scratch)
        (root / ".git/info").mkdir(parents=True)
        (root / ".git/info/exclude").write_bytes(b"/root-only.c\n/root.c\n*.bak\n/nested/drop.c\nvendor/\n")
        (root / ".gitignore").write_bytes(b"!root.c\n")
        (root / ".ignore").write_bytes(b"!allowed.bak\n")
        for name in sample:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"spin_lock\n")
        (root / "nested/.gitignore").write_bytes(b"!local.bak\n")
        return check_ignore_case(root, programs, "git_exclude", sample)


def check_git_boundaries(folder, programs):
    # Inherited Git rules end at a nested repository, while .ignore and .rgignore keep applying.
    sample = {
        "local-git.c": 0, "ancestor.c": 1, "plain.c": 0, "source/tracked.c": 0, "source/local.c": 1,
        "source/root-only.c": 0, "source/dir/root-only.c": 1, "source/allowed.c": 1,
        "source/carried.c": 0, "source/nested/carried.c": 1, "source/nested/tracked.c": 1,
        "source/nested/inner.c": 0, "source/nested/plain.c": 0,
        "source/shared/git.c": 0, "source/shared/dir/git.c": 1, "source/shared/skip.c": 0, "source/shared/log.c": 0,
        "source/nested/rg.c": 0, "source/empty/tracked.c": 1, "source/empty/plain.c": 0,
        "linked/local.c": 0, "linked/root-only.c": 0, "linked/dir/root-only.c": 1,
        "linked/allowed.c": 1, "linked/rg.c": 0, "linked-absolute/local.c": 0,
        "separate/store-only.c": 1, "separate/own.c": 0, "malformed/own.c": 0, "jujutsu/own.c": 0,
    }
    with TemporaryDirectory(dir=folder) as scratch:
        parent = Path(scratch).resolve()
        (parent / ".git").mkdir()
        (parent / ".gitignore").write_bytes(b"ancestor.c\n")
        (parent / ".ignore").write_bytes(b"ancestor.c\n")
        root = parent / "search"
        git = root / "source/.git"
        rel = git / "worktrees/linked space"
        absolute = git / "worktrees/linked-absolute"
        store = root / ".separate"
        (root / "source/empty/.git").mkdir(parents=True)
        (root / "jujutsu/.jj").mkdir(parents=True)
        files = {
            ".gitignore": b"/local-git.c\n", ".ignore": b"plain.c\n!allowed.c\n", ".rgignore": b"rg.c\n",
            "source/.git/info/exclude": b"local.c\n/root-only.c\nallowed.c\ncarried.c\n",
            "source/.gitignore": b"tracked.c\n!local.c\n",
            "source/nested/.git/info/exclude": b"inner.c\n",
            "source/.gitignore.rules": b"/git.c\n", "source/.ignore.rules": b"skip.c\n",
            "source/.rgignore.rules": b"log.c\n",
            "linked/.git": f"gitdir: {rel}\r\nignored second line\n".encode(),
            "linked-absolute/.git": f"gitdir: {absolute}\n".encode(),
            "source/.git/worktrees/linked space/commondir": b"../..\r\n",
            "source/.git/worktrees/linked-absolute/commondir": f"{git}\n".encode(),
            "separate/.git": f"gitdir: {store}\n".encode(), ".separate/info/exclude": b"store-only.c\n",
            "malformed/.git": b"invalid marker\n",
            **{f"{name}/.gitignore": b"own.c\n" for name in ("separate", "malformed", "jujutsu")},
            **dict.fromkeys(sample, b"spin_lock\n"),
        }
        for name, data in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        for name in (".gitignore", ".ignore", ".rgignore"):
            (root / "source/shared" / name).symlink_to(f"../{name}.rules")
        (root / "source/shared/link.c").symlink_to("dir/git.c")
        return check_ignore_case(root, programs, "git_boundaries", sample)


def check_ignore_rules(folder, programs):
    # Exercise brace expansion and source precedence independently of directory order.
    sample = {
        "src/[debug].bin": 0, "src/[release].bin": 0, "src/[{debug,release}].bin": 1, "[debug].bin": 1,
        "main.qq": 1, "src/main.rs": 1, "report.qq": 0, "src/report.rs": 0,
        "keep.obj": 1, "drop.dep": 0, "drop.bäk": 0,
        "raw.{qq,rs}": 1, "src/raw.{qq,rs}": 1, "src/{literal,value}.c": 0,
        "src/value.c": 1, "cache-tmp/drop.c": 0, "src/cache-build/drop.c": 0,
        "src/cache-tmp": 1, "src/cache-{tmp,build}/keep.c": 1,
        "empty.c": 1, "src/empty.c": 1, "src/emptyyes.c": 0,
        "all.c": 0, "src/all.c": 0, "src/allz.c": 1,
        "src/path-empty.c": 1, "src/path-emptyyes.c": 0, "src/path-all.c": 0,
        "keep.qq": 0, "src/sub/keep.qq": 1, "other/sub/keep.qq": 0,
        "src/a.txt": 0, "src/b.txt": 0, "src/c.txt": 1,
        "qC2.log": 0, "qq2.log": 1, "src/q92.log": 1,
        "posix/file1.log": 0, "posix/filed].log": 1, "slot1.log": 1, "slotQ.log": 0,
        "axa.c": 0, "src/cxb.c": 0, "dxa.c": 0, "-xa.c": 1, "src/-xa.c": 1,
        "src/narrow-a": 0, "src/narrow-c": 0, "src/narrow-d": 1, "src/narrow-z": 1,
        "trace-7.log": 0, "src/trace-8.txt": 0, "trace-x.log": 1, "trace-3{.log,.txt}": 1,
        "level-xa": 0, "level-4b": 1, "src/level-zc": 0,
        "Aq": 0, "src/Bq": 0, "Cd": 0, "Ad": 1, "Cq": 1,
        "pre-ZZ42": 0, "pre-Z7-42": 0, "pre-ZZ47": 1, "pre-T7-42": 0, "pre-T7-41": 1,
        "src/98Qz7": 0, "src/98Jf6": 0, "98Vg8": 0, "98vG8": 1,
        "91.w": 0, "91KW9": 0, "91.v": 1, "91kw9": 1,
        "src/9/u": 0, "src/8/u": 1, "src/q/u": 0, "src/Q/u": 1,
        "src/east/u": 0, "src/west/u": 0, "src/rest/u": 1, "east/u": 1,
        "src/a/v": 0, "src/ab/v": 1, "src/zoo/v": 0,
        "src/{foo.c": 1, "src/foo}.c": 1, "root{foo.c": 1,
        "src/{a,{b,c}": 1, "src/{a,b": 1, "src/{a,c": 1,
        "src/{class.c": 0, "src/}class.c": 0, "src/class.c": 1,
        "notes": 1, "\ufeffnotes": 0,
        "root.tmp": 1, "src/sub/keep.tmp": 1, "src/drop.bak": 0, "src/keep.bak": 1,
        "src/sub/drop.gen": 0, "src/keep.gen": 1, "src/sub/keep.gen": 1, "keep.gen": 0,
        "src/dir-marker/hide.c": 0, "other/dir-marker": 1,
        "src/dir-path/hide.c": 0, "other/src/dir-path/keep.c": 1,
        "lex[.txt": 0, "src/lex[.txt": 1, "src/open[one.log": 0, "src/open-one.log": 1,
        "cache[dir/child.txt": 0, "other/cache[dir/child.txt": 1,
        "pair-b[.in": 0, "pair-x[.in": 0, "pair-c[.in": 1,
        "pick[.c": 0, "pick.b": 0, "pick.c": 1,
        "keep[note.txt": 1, "drop[note.txt": 0, "bad[z-.txt": 1,
        "range-b.c": 0, "range-1.c": 1, "src/path-b.c": 0, "other/path-b.c": 1,
        "branch-x.log": 0, "branch-y.log": 1, "branch-all.log": 0,
        "blend-x[.c": 0, "blend-y[.c": 1, "invalid-b.dat": 1,
        "named-.dat": 1, "named-4.dat": 0, "named-B.dat": 0, "named-a.dat": 1,
        "chained-.dat": 1, "chained-_.dat": 0, "chained-y.dat": 0, "chained-7.dat": 1,
        "src/foo": 1, "src/x/foo": 0, "src/x/y/foo": 1, "src/y/foo": 0,
        "p/a/0/z": 1, "p/file/a/0/z": 0, "p/f/g/a/0/z": 1, "p/fast/m/a/0/z": 0,
        "r/a/hit": 0, "r/ab/c/hit": 0,
        "branch/post/leaf": 1, "branch/post/a/leaf": 0, "branch/token/leaf": 0,
        "trace/a.log": 0, "src/trace/b/a.log": 0, "src/trace-old.log": 0, "trace,other.log": 1,
        "src/scope/a.rec": 1, "scope/a.rec": 0, "scope-alt.rec": 0, "src/scope-alt.rec": 1,
        "merge/last": 1, "merge/x/last": 0, "merge/x/y/last": 1,
        "flat/log": 1, "flat/x/log": 0, "flat/x/y/log": 1,
        "tree/log": 0, "tree/x/log": 0, "tree/x/y/log": 0,
        "dirs/file": 1, "dirs/a/file": 0, "dirs/open/file": 1, "dirs/open/sub/file": 0,
        "reopen/a/b/file": 1, "prefixed/a/b/file": 1,
        "b/f/x/end": 0, "b/f,c/end": 1,
        "drop.aa.01": 0, "drop.hh.08": 0, "src/drop.ii.01": 0, "drop.ii.08": 0, "drop.ii.09": 1,
        "restore.ii.08": 1, "restore.jj.08": 0, "src/restore.ii.08": 0,
        "path/a/b/end": 1, "path/a0b/end": 0, "path/axb/end": 1,
        "chunk-" + "2" * 32 + ".js": 0, "chunk-" + "2" * 31 + "x.js": 1,
    }
    with TemporaryDirectory(dir=folder) as scratch:
        root = Path(scratch)
        (root / ".git").mkdir()
        (root / ".gitignore").write_bytes(
            b"*.tmp\n*.{qq,rs}\n!main.{qq,rs}\n\\{literal,value\\}.c\ncache-{tmp,build}/\n"
            b"src/{foo.c\nsrc/foo}.c\n/root{foo.c\nsrc/{a,{b,c}\nsrc/[{}]class.c\n"
            b"posix/file[[:digit:]].log\nslot[![:digit:]].log\n"
            b"src/path-empty{{},yes}.c\nsrc/path-all{{,}{,},}.c\n"
            b"/lex[.txt\nsrc/open[*.log\n/cache[dir/\npair-[bx][.in\npick{[.c,.b}\n"
            b"*note*.txt\n!keep[note.txt\nbad[z-.txt\n"
            b"/src/narrow-[a-z-c]\n"
            b"range-[a\\-c].c\n/src/path-[a\\-c].c\nbranch-{[x\\],all}.log\n"
            b"blend-[x\\][{.c,.h}\ninvalid-[^z-a].dat\n"
            b"named-[[:digit:]-\\].dat\nchained-[A-\\-z].dat\n"
            b"src/{x,**}/foo\np/{{**/m,**},e}/{a,b,c,d}/{0,1,2,3}/z\n"
            b"r/a{**/,}**/hit\nbranch/{**/token,post/**}/leaf\nmerge/{*}*/last\nb/{f\\,**,c}/end\n"
            b"trace{\\,**,-old}.log\n/scope{\\{**,-alt}.rec\n"
            b"flat/**\\/log\ntree/**/log\n"
        )
        long_tail = b"{a,b}.txt"
        with (root / ".gitignore").open("ab") as ignore:
            ignore.write(b"{[AB]q,Cd}\n")
            ignore.write(b"*{[Z]Z,{Z,T}7-}42*\n")
            ignore.write(b"*{Qz7,{Jf6,Vg8}}\n*{.w,[K][W][9]}\n")
            # The last row of this product starts after the first 64 alternatives.
            choices = b"{aa,bb,cc,dd,ee,ff,gg,hh,ii}.{01,02,03,04,05,06,07,08}\n"
            ignore.write(b"drop." + choices + b"restore.*\n!/restore." + choices)
            ignore.write(b"path/a[.-0]{b,c}/end\nchunk-" + b"[!a-zA-Z]" * 32 + b".{js,css}\n")
            ignore.write(b"empty{{},yes}.c\nall{{,}{,},}.c\nq[A-Z0-4]{1,2}.log\n[a-b-d]x{a,b}.c\n")
            ignore.write(b"*" * (512 - len(long_tail)) + long_tail + b"\n")
            ignore.write(b"dir-marker\\/\nsrc/dir-path\\/\n")
        (root / "src").mkdir()
        # Skip both leading byte order marks. The one on line two belongs to the filename.
        (root / ".ignore").write_bytes(
            "\ufeff\ufeff!*.tmp\n\ufeffnotes\n".encode()
            + b"*.bak\ntrace-[[:digit:]]{.log,.txt}\nlevel-[![:digit:]]{{a,b},c}\n"
        )
        # A malformed UTF-8 line must neither hide a file nor discard the next rule.
        (root / ".rgignore").write_bytes(b"*.gen\r\n*.{obj,b\xe4k}\r\n*.{dep,b\xc3\xa4k}\r\n")
        (root / "src/.gitignore").write_bytes(b"!keep.{qq,rs}\n*.tmp\n!*.bak\n{east,west,[q9]}/u\n{zoo,?}/v\n")
        (root / "src/.ignore").write_bytes(b"!keep.bak\n!*.gen\n")
        (root / "src/.rgignore").write_bytes(b"!keep.gen\n[[]{debug,release}[]].bin\n")
        for name in sample:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"spin_lock\n")
        # A recursive prefix alone matches every directory after removing the final slash.
        (root / "dirs/.gitignore").write_bytes(b"**//\n!**/open/\n")
        (root / "reopen/.gitignore").write_bytes(b"*/\n!/**/**//\n")
        (root / "prefixed/.gitignore").write_bytes(b"a/**//\n")
        return check_ignore_case(root, programs, "ignore_rules", sample, modes=("repo",))


def check_hidden_rules(folder, programs):
    # Hidden entries need explicit allowances, including children of an allowed directory.
    sample = {
        "visible": 1, "plain-denied": 0, ".allow": 1, ".untouched": 0, ".higher-denied": 0,
        ".allow-dir/main.c": 1, ".allow-dir/.hidden": 0,
        ".allow-dir/.allow-nested": 1, ".deny-dir/main.c": 0,
        ".deny-dir/.reachable-if-open": 0, ".prio-dir/main.c": 1,
    }
    with TemporaryDirectory(dir=folder) as scratch:
        root = Path(scratch)
        (root / ".git").mkdir()
        (root / ".gitignore").write_bytes(
            b"plain-denied\n!.allow\n!.allow-dir/\n!.higher-denied\n!.deny-dir/.reachable-if-open\n.prio-dir/\n"
        )
        (root / ".ignore").write_bytes(b".higher-denied\n!.prio-dir/\n")
        for name in sample:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"spin_lock\n")
        (root / ".allow-dir/.gitignore").write_bytes(b"!.allow-nested\n")
        return check_ignore_case(root, programs, "hidden_rules", sample)


def check_output_batches(folder, exe):
    import resource

    # More than 64 KiB per worker on average. A newline in a path is not a record boundary.
    with TemporaryDirectory(dir=folder) as scratch:
        root = Path(scratch)
        counts = {}
        for group in range(8):
            (root / str(group)).mkdir()
            for i in range(160):
                name = f"{group}/{i:03}\n" + "x" * 210
                count = i % 11 + 1
                (root / name).write_bytes(b"spin_lock spin_lock\n" * count)
                counts[os.fsencode(name)] = count
        expected = fixtures.canonical(counts)
        # The wire format also includes a leading ./ for every path.
        size = len(expected) + 2 * len(counts)
        query = ("fixed", "spin_lock")
        for workers in (1, 4):
            check_search(root, exe, "qq", "byte", "output_batches", query, expected, workers)
            cmd = command(exe, "qq", workers, "byte", query)
            for limit in (1, size - 1):
                def short_write():
                    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

                with TemporaryFile() as out:
                    p = subprocess.run(cmd, cwd=root, stdout=out, stderr=subprocess.PIPE,
                                       preexec_fn=short_write, timeout=25)
                    if p.returncode != 1 or p.stderr or out.tell() != limit:
                        raise ValueError(f"qq workers={workers} short write at {limit} bytes, "
                                         f"exit {p.returncode}, wrote {out.tell()}, {p.stderr[:240]!r}")


def check_byte_order_mark(folder, exe, program):
    mark = "\ufeff".encode()
    sample = {
        b"first": mark + b"test\n", b"twice": mark * 2 + b"test", b"only": mark,
        b"later": b"x\n" * 32768 + mark + b"test\n", b"blank": mark + b"\n",
        # The first 64 KiB ends between the two halves of a surrogate pair.
        b"little": b"\xff\xfe" + ("x" * 32766 + "\U0001f50e\ntest\n\n").encode("utf-16-le"),
        # Four UTF-8 bytes straddle the output boundary after 65,534 bytes.
        b"big": b"\xfe\xff" + ("\ufefftest\n" + "\u6f22" * 21843 + "\U0001f50e").encode("utf-16-be"),
        b"partial": b"\xff\xfe\x00\xd8t\0\n\0\x00",
        b"truncated": b"\xfe\xff\xd8\x00\x01", b"nul": b"\xfe\xff" + "test\n\0".encode("utf-16-be"),
    }
    queries = (
        ("fixed", "\ufeff"), ("regex", "^test$"), ("regex", "^$"),
        ("fixed", "\U0001f50e"), ("fixed", "\ufffd"), ("regex", "^\ufffd$"),
    )

    modes = ("byte", "repo")
    with TemporaryDirectory(dir=folder) as scratch:
        root = Path(scratch)
        for path, data in sample.items():
            (root / path.decode()).write_bytes(data)
        for mode in modes:
            for query in queries:
                expected = fixtures.canonical({
                    path: fixtures.line_count(fixtures.repository_text(data) if mode == "repo" else data, *query)
                    for path, data in sample.items()
                })
                check_search(root, exe, program, mode, "byte_order_mark", query, expected, 4)
    return len(queries) * len(modes)


def check(folder, programs):
    sample = fixtures.controls(folder)
    ignore_controls = check_git_exclude(folder, programs) + check_git_boundaries(folder, programs)
    ignore_controls += check_ignore_rules(folder, programs) + check_hidden_rules(folder, programs)
    # Upstream rg can print results before seeing a late NUL. The local apps
    # withhold a file's count until they know that all its blocks are text.
    late = {
        folder / "wide/late": b"spin_lock\n" + b"z" * 65536 + b"\0",
        # The fourth block cancels both a complete match and one in a long line.
        folder / "wide/late-long": b"spin_lock\nspin_lock".ljust(3 * 65536, b"z") + b"\0",
    }
    checks = {}
    for program, exe in programs.items():
        rejected = 0 if program == "rg" else check_rejections(folder, exe, program)
        for path, data in late.items():
            if program == "rg":
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(data)
        count = ignore_controls + check_byte_order_mark(folder, exe, program) if program in REPO else 0
        if program == "qq":
            check_output_batches(folder, exe)
            count += 2
            rejected += 4
        for mode in ("byte", "repo") if program in REPO else ("byte",):
            for k, query in PATTERNS.items():
                expected = fixtures.canonical({
                    path.encode(): fixtures.line_count(data, *query)
                    for path, data in sample.items() if mode == "byte" or fixtures.included(path)
                })
                for n in (1, 4):
                    check_search(folder, exe, program, mode, k, query, expected, n)
                    count += 1
        checks[program] = dict(searches=count, rejected=rejected)
        print(f"{program} passed {count} search controls", flush=True)
    return checks
