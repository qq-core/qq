"""Pinned Linux projection and a separate bytes-based oracle for the shared search contract."""
import hashlib
import os
import re
import shutil
import tarfile
from pathlib import Path
from stat import S_ISREG
from urllib.request import urlopen

ARCHIVE = "linux-6.12.tar.xz"
URL = "https://cdn.kernel.org/pub/linux/kernel/v6.x/" + ARCHIVE
SHA256 = "b1a2562be56e42afb3f8489d4c2a7ac472ac23098f1ef1c1e40da601f54625eb"
EXTENSIONS = {".c", ".h", ".rs", ".S", ".dts", ".dtsi", ".cc", ".cpp", ".py", ".go", ".rst"}
QUERIES = {
    "literal": ("fixed", "spin_lock"),
    "regex": ("regex", r"EXPORT_SYMBOL(_GPL)?\([A-Za-z_][A-Za-z0-9_]*\)"),
    "rare": ("fixed", "start_kernel(void)"),
    "decl": ("regex", r"^[ \t]*(struct|union|enum)[ \t]+[A-Za-z_][A-Za-z0-9_]*[ \t]*\{"),
}
UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")
UTF8_MARK = b"\xef\xbb\xbf"
COVERAGE_QUERY = ("regex", "$")
REFERENCE_CASES = (*QUERIES, "coverage")
RULES = {
    ".gitignore": b"# Source filter\n/tools/\n*.dts\n!/arch/arm64/**/*.dts\n",
    "drivers/net/.gitignore": b"/wireless/\n",
}

# Number of regular files and digest of the tree, queries and answers, independent of the host page size.
PROJECTIONS = {
    "fixture": (70_553, "3374ee5d1f9f382e500978fbff53f090576dbcf983ba4e72495b47a727ec42e8"),
    "linux": (70_909, "16126580de668a4d5b2aedf507289aa0113f79909842c7df29ec075f25c64f2c"),
    "linux-all": (86_618, "f21744e6a20f382a4a879639c78806d773d685d099cf3e733557a656bb1aaf28"),
}


def regex_rejections(program):
    diagnostic = b"invalid or too complex regular expression\n" if program == "qq" else None
    yield ["1", "regex", "["], diagnostic
    if diagnostic is not None:
        yield ["1", "regex", "^a{65535}c$"], diagnostic


def included(path):
    # Independent of the glob implementations in the programs.
    return not (path in ("edge/even\\", "edge/odd\\ ") or
                path in ("edge/desc/drop.c", "edge/prune/skip.c", "edge/dirs/sub/skip.c") or
                path in ("edge/bom-root.c", "edge/bom/first.c", "edge/bom/\ufefflater.c") or
                path.startswith(("tools/", "drivers/net/wireless/")) or
                (path.endswith(".dts") and not path.startswith("arch/arm64/")))


def extract(work, archive, ignore_files="fixture"):
    from apps.flagship import digest

    if not archive:
        archive = work / ARCHIVE
        with urlopen(URL, timeout=120) as response, archive.open("xb") as f:
            shutil.copyfileobj(response, f)
    if digest(archive) != SHA256:
        raise ValueError(f"Expected the official {ARCHIVE}")
    tree = work / "linux"
    tree.mkdir()
    all_files = ignore_files == "linux-all"
    with tarfile.open(archive, "r|xz") as tar:
        for entry in tar:
            name = Path(entry.name)
            if not entry.isfile() or name.parts[0] != "linux-6.12":
                continue
            if not all_files:
                rule = ignore_files == "linux" and name.name == ".gitignore"
                if not rule and (name.suffix not in EXTENSIONS or name.name.startswith(".")):
                    continue
                if any(s.startswith(".") for s in name.parts[:-1]):
                    continue
            data = tar.extractfile(entry).read()
            if not all_files and (b"\0" in data or data.startswith(UTF8_MARK) or "\n" in entry.name):
                continue
            out = tree.joinpath(*name.parts[1:])
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("xb") as f:
                f.write(data)
    if ignore_files != "fixture":
        (tree / ".git").mkdir()
    else:
        add_rules(tree)


def add_rules(tree):
    (tree / ".git").mkdir()
    for name, data in RULES.items():
        (tree / name).write_bytes(data)


def files(tree, tree_hash, *, all_files):
    # Never traverse links when rescanning the prepared tree.
    if tree.is_symlink() or not (tree / ".git").is_dir():
        raise ValueError("Expected a private source tree with a Git directory")
    for folder, children, names in os.walk(tree, onerror=raise_io):
        for name in children + names:
            path = Path(folder) / name
            if path.is_symlink():
                raise ValueError(f"Unexpected symlink {path}")
        relative = Path(folder).relative_to(tree).as_posix()
        tree_hash.update(b"D" + os.fsencode(relative) + b"\0")
        children.sort()
        for name in sorted(names):
            path = Path(folder) / name
            rel = path.relative_to(tree).as_posix()
            info = path.lstat()
            if not S_ISREG(info.st_mode) or (not all_files and name.startswith(".") and name != ".gitignore"):
                raise ValueError(f"Unexpected file {rel}")
            if info.st_nlink != 1:
                raise ValueError(f"Unexpected hardlink {rel} in the private corpus")
            data = path.read_bytes()
            tree_hash.update(b"F" + os.fsencode(rel) + b"\0" + hashlib.sha256(data).digest())
            yield rel, data, name == ".gitignore"


def raise_io(error):
    raise error


def repository_text(data):
    if data.startswith(UTF16_MARKS):
        return data.decode("utf-16", "replace").removeprefix("\ufeff").encode()
    return data.removeprefix(UTF8_MARK)


def scan_projection(tree, page_size, visit=None, *, ignore_files="fixture"):
    """Hash the tree and count file pages for each cache budget."""
    h = hashlib.sha256()
    pages = dict(page_size=page_size, full=0, byte=0, repo=0)
    all_files = ignore_files == "linux-all"
    for rel, data, rule in files(tree, h, all_files=all_files):
        count = (len(data) + page_size - 1) // page_size
        pages["full"] += count
        # A NUL can stop a scan early. Count file pages in each mode that reads the full text.
        binary = all_files and b"\0" in data
        parts = rel.split("/")
        byte = not any(part.startswith(".") for part in parts)
        if byte and not binary:
            pages["byte"] += count
        if ignore_files != "fixture":
            # In this archive the root tags rule excludes one directory. Hidden files have exceptions.
            repo = "tags" not in parts
        elif rule:
            if data != RULES.get(rel):
                raise ValueError(f"Unexpected contents in {rel}")
            # Fixture rules are read as metadata only.
            pages["repo"] += count
            continue
        else:
            repo = included(rel)
        if repo:
            if all_files and data.startswith(UTF16_MARKS):
                binary = b"\0" in repository_text(data)
            if not binary:
                pages["repo"] += count
        if visit is not None:
            modes = ["byte"] if byte else []
            if repo:
                modes.append("repo")
            if modes:
                visit(rel, data, modes)
    return h.hexdigest(), pages


def line_count(data, kind, pattern):
    if not data or b"\0" in data:
        return 0
    expr = pattern.encode()
    if kind == "fixed":
        expr = re.escape(expr)
    elif rb"\B" in expr:
        # Before Python 3.14, \B missed empty lines. Match whole escapes to preserve literal backslashes.
        expr = re.sub(rb"\\.", lambda m: rb"(?!\b)" if m[0] == rb"\B" else m[0], expr)
    search = re.compile(expr, re.ASCII).search
    return sum(search(line) is not None for line in data.removesuffix(b"\n").split(b"\n"))


def canonical(counts):
    return b"".join(p + b"\0%d\n" % n for p, n in sorted(counts.items()) if n)


def parse_counts(output, *, prefix):
    counts = {}
    pos = 0
    while pos < len(output):
        sep = output.index(b"\0", pos)
        end = output.index(b"\n", sep + 1)
        if not output.startswith(prefix, pos):
            raise ValueError("Expected a path relative to the search root")
        name = output[pos + len(prefix):sep]
        value = output[sep + 1:end]
        if not name or name in counts or not value.isdigit() or value.startswith(b"0"):
            raise ValueError(f"Invalid or duplicate result for {name!r}")
        counts[name] = int(value)
        pos = end + 1
    return counts


def ignore_files(corpus):
    label = corpus.get("ignore_files", "fixture")
    if not isinstance(label, str) or label not in PROJECTIONS:
        raise ValueError("Unknown Linux projection")
    return label


def check_projection(corpus):
    from apps.flagship import identity_json

    # Rehashing the files alone would accept a smaller tree with matching replacement results.
    pinned = {key: corpus.get(key) for key in ("url", "archive_sha256", "tree_sha256", "queries", "tiers")}
    actual = hashlib.sha256(identity_json(pinned).encode()).hexdigest()
    _, expected = PROJECTIONS[ignore_files(corpus)]
    if actual != expected:
        raise ValueError(f"Unexpected Linux projection or reference results: {actual}")


def counts_for(data, mode):
    if mode == "repo":
        data = repository_text(data)
    if b"\0" in data:
        return {}
    results = {k: line_count(data, *q) for k, q in QUERIES.items()}
    results["coverage"] = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
    return results


def reference(work, ignore_files="fixture"):
    stats = {mode: dict(files=0, bytes=0, results={}) for mode in ("byte", "repo")}
    counts = {mode: {k: {} for k in REFERENCE_CASES} for mode in stats}
    paths = {mode: [] for mode in stats}
    if ignore_files == "linux-all":
        for info in stats.values():
            info["binary_files"] = 0

    def count_lines(rel, data, modes):
        key = os.fsencode(rel)
        results = counts_for(data, modes[0])
        for mode in modes:
            if mode != modes[0] and data.startswith((UTF8_MARK, *UTF16_MARKS)):
                results = counts_for(data, mode)
            stats[mode]["files"] += 1
            stats[mode]["bytes"] += len(data)
            if ignore_files == "linux-all":
                paths[mode].append(key)
                stats[mode]["binary_files"] += int(not results)
            for k, n in results.items():
                if n:
                    counts[mode][k][key] = n

    tree_sha256, pages = scan_projection(work / "linux", os.sysconf("SC_PAGE_SIZE"), count_lines,
                                         ignore_files=ignore_files)
    for mode, info in stats.items():
        if paths[mode]:
            raw = b"".join(p + b"\0" for p in sorted(paths[mode]))
            info["paths_sha256"] = hashlib.sha256(raw).hexdigest()
        if info["bytes"] < 2**30:
            raise ValueError("Each tier must scan at least 1 GiB")
        for k, hits in counts[mode].items():
            expected = canonical(hits)
            if not expected:
                raise ValueError(f"No {mode} matches for {k}")
            (work / f"{mode}-{k}.out").write_bytes(expected)
            info["results"][k] = dict(files=len(hits), lines=sum(hits.values()),
                                      sha256=hashlib.sha256(expected).hexdigest())
    corpus = dict(url=URL, archive_sha256=SHA256, tree_sha256=tree_sha256, tiers=stats,
                  queries=QUERIES, ignore_files=ignore_files, cache_pages=pages)
    check_projection(corpus)
    return corpus


def controls(folder):
    # The final c is at the end of a read. The end assertion sees LF or EOF there.
    block_end = b"a" * (3 * 65536 - 1) + b"c"
    sample = {
        "deep/anchor-eof": block_end,
        "deep/anchor-lf": block_end + b"\n",
        "deep/anchor-continues": block_end + b"d\n",
        "deep/regex-prefix": b"E" * (3 * 65536 - 7) + b"EXPORT_SYMBOL(_a1)\n",
        "deep/regex-suffix": b"x" * (3 * 65536 - 14) + b"EXPORT_SYMBOL(foo)\n",
        "deep/regex-reject": b"x" * (3 * 65536) + b"EXPORT_SYMBOL!(foo)\n",
        "deep/pair-carry": b"x" * (65536 - 1) + b"a@x\nc_z",
        "deep/pair-stream": b"x" * (2 * 65536 - 1) + b"bZy\na\n@x\nc_z",
        "pairs": b"c_z a?x a@x bZy\na?Q bZQ c_Q\naAx\nc_z\na@x\nb@\nc_",
        "deep/scanner-tail": b"x" * (65536 - 2) + b"\naz\na\nz\nbdz bz\nbz",
        "deep/scanner-stream": b"x" * (2 * 65536 - 1) + b"ez\naz\n",
        # The declaration keyword straddles the second read boundary of an unfinished line.
        "deep/declaration-split.c": b"\t" + b" " * (2 * 65536 - 3) + b"struct node {\n",
        "deep/pike-word-hit": b"x" * (3 * 65536 - 4) + b"\xffEXPORT_SYMBOL(" + b"f" * 65
                             + b")\nignore\nEXPORT_SYMBOL(" + b"g" * 65 + b")\nnot_a_match\n",
        "deep/pike-word-miss": b"x" * (3 * 65536 - 3) + b"EXPORT_SYMBOL(" + b"f" * 65 + b")\n",
        "main.c": b"spin_lock spin_lock\r\n\nEXPORT_SYMBOL_GPL(fun)\nstart_kernel(void)",
        "other.h": b"abc\r\nabc\n\n\n\xffspin_lock\nliteral.*\n",
        "declarations.h": b"struct page_state {\n\tunion address\t{\n  enum state {\n",
        "declaration-near-misses.h": b"struct forward;\nunion 9invalid {\n// enum state {\nstruct page_state extra {\n",
        "utf8/\u03bb": "caf\u00e9 spin_lock\n".encode(),
        "empty": b"",
        "boundaries": b"\n\\B\nB\n\\\n",
        "shortened": b"spin_loc\nEXPORT_SYMBOL(7bad)\n",
        "repetition": b"a" * 65536 + b"c\n",
        "edge/tab\tline\nraw": b"spin_lock\n",
        "binary": b"spin_lock\n\0start_kernel(void)",
        "deep/words": b"prefixed\nspin_lock\n".ljust(3 * 65536 - 4, b"a") + b"spin_lock spin_lock",
        "deep/literal-eof": b"x" * (3 * 65536 - 4) + b"spin_lock",
        "deep/literal-lf": b"x" * (3 * 65536 - 4) + b"spin_lock\nspin_lock\n",
        "deep/early": b"spin_lock" + b"a" * (3 * 65536) + b"\nstart_kernel(void)",
        "deep/nested/name with spaces": b"EXPORT_SYMBOL(x)\n\n",
        "tools/format": b"spin_lock\nstruct formatter {\n",
        "drivers/net/wireless/skip": b"spin_lock\n",
        "drivers/net/deeper/wireless/keep": b"spin_lock\n",
        "arch/arm64/deep/keep.dts": b"spin_lock\n",
        "arch/arm/skip.dts": b"spin_lock\n",
    }
    for name in ("even\\", "even\\ ", "odd\\", "odd\\ "):
        sample["edge/" + name] = b"spin_lock\n"
    for name in ("desc/keep.c", "desc/drop.c", "prune/skip.c", "dirs/keep.c", "dirs/sub/skip.c"):
        sample["edge/" + name] = b"spin_lock\n"
    for name in ("bom-root.c", "bom/edge/bom-root.c", "bom/first.c", "bom/deeper/first.c",
                 "bom/later.c", "bom/\ufefflater.c"):
        sample["edge/" + name] = b"spin_lock\n"
    # Put a matching line just before, at and just after the initial prefilter probe.
    for offset in (511, 512, 513):
        sample[f"deep/prefilter-{offset}"] = b"timeout\n" + b"x" * (offset - 9) + b"\ntimeout\n"
    for i in range(32):
        sample[f"d{i}/edge"] = b"x" * (65520 + i) + b"spin_lock\nEXPORT_SYMBOL(_a1)\n"
    # Sharing file batches must preserve path bytes and the short final batch.
    for i in range(141):
        sample[f"wide/test-{i}.c"] = b"spin_lock\n" if i % 3 else b"no match"
    sample["wide/add\nline.c"] = b"spin_lock\n"
    sample["wide/skip.dts"] = b"spin_lock\n"
    for name, data in sample.items():
        dst = folder / name
        dst.parent.mkdir(exist_ok=True, parents=True)
        dst.write_bytes(data)
    add_rules(folder)
    # Two backslashes leave both spaces unescaped. A third quotes the first space.
    escaped_spaces = rb"even\\  " + b"\n" + rb"odd\\\  " + b"\n"
    descendants = b"desc/**\n!desc/keep.c\nprune/\n!prune/**\ndirs/**/\n"
    (folder / "edge/.gitignore").write_bytes(escaped_spaces + descendants)
    bom = b"\xef\xbb\xbf"
    (folder / ".gitignore").write_bytes(bom + b"/edge/bom-root.c\n" + RULES[".gitignore"])
    (folder / "edge/bom/.gitignore").write_bytes(bom + b"/first.c\r\n" + bom + b"later.c\r\n")
    (folder / ".hidden").write_bytes(b"spin_lock")
    (folder / ".git" / "skip").write_bytes(b"spin_lock")
    (folder / "deep/.cache").mkdir()
    (folder / "deep/.cache/hide").write_bytes(b"spin_lock")
    (folder / "alias").symlink_to("main.c")
    (folder / "loop").symlink_to(".", target_is_directory=True)
    return sample
