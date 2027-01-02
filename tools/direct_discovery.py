"""Find expected test cases and standalone program entry points before running them."""
from collections import Counter
import hashlib
import json
from operator import attrgetter
import os
from os.path import normcase
from pathlib import Path
import re
from stat import S_ISLNK
import subprocess

from direct_host import unique_fields
from mir_driver import declared_tests


_ENTRY_NAME = attrgetter("name")


class Filters:
    """Track all requested inputs, including several terms that select the same source."""

    def __init__(self, root, sdk, terms):
        self.unmatched = set(terms or ())
        self.paths = {}
        self.fragments = []
        folders = (root / "tests", root / "std", root / "selfhost", root / "bench/apps")
        if not root.is_relative_to(sdk):
            folders += (sdk,)
        for term in self.unmatched:
            if not term:
                raise ValueError("empty filter")
            item = Path(term)
            path = Path(os.path.abspath(root / item))
            # A file copied from a report must not match a nested fixture with the same suffix.
            reported = item.is_absolute() or ".." in item.parts or any(path.is_relative_to(f) for f in folders)
            if reported and normcase(path.name).endswith(".qq"):
                self.paths.setdefault(path, []).append(term)
            else:
                self.fragments.append(term)

    def select(self, name, path=None, *, require_tests=False):
        if not self.paths and not self.fragments:
            return not require_tests or bool(declared_tests(path))
        files = self.paths.get(path, ())
        parts = self.fragments and [term for term in self.fragments if term in name]
        if not (files or parts) or (require_tests and not declared_tests(path)):
            return False
        self.unmatched.difference_update(files, parts)
        return True

    def check(self):
        if self.unmatched:
            raise ValueError("no matching cases for " + ", ".join(map(repr, sorted(self.unmatched))))


def _walk(folder):
    pending = [folder]
    while pending:
        parent = pending.pop()
        dirs, files = [], []
        with os.scandir(parent) as entries:
            for entry in sorted(entries, key=_ENTRY_NAME):
                (dirs if entry.is_dir(follow_symlinks=False) else files).append(entry)
        yield parent, dirs, files
        pending.extend(Path(entry.path) for entry in reversed(dirs) if not os.path.islink(entry.path))


def inventory(root, sdk, *, sources=None):
    """Fingerprint inputs and optionally collect the same suite files for all targets."""
    digest = hashlib.sha256()

    def add(key, data):
        digest.update(os.fsencode(key) + b"\0")
        digest.update(hashlib.sha256(data).digest())

    suites = (
        ("std", sdk, (".qq",)), ("tests", root / "tests", (".qq",)),
        ("selfhost", root / "selfhost", (".qq",)),
        # Runner modules import shared helpers and test data from across bench.
        ("bench", root / "bench", (".qq", ".py")),
    )
    project = False
    for name, folder, suffixes in (*suites, ("project", root, (".qq",)), ("tools", root / "tools", (".py",))):
        # A partial checkout can omit a suite. Once present, every directory must be readable.
        try:
            mode = folder.lstat().st_mode
        except FileNotFoundError:
            continue
        if name in ("tests", "selfhost") and S_ISLNK(mode):
            # An explicit test directory must be a real directory.
            add(name + "/", os.fsencode(folder.readlink()))
            continue
        selected = [] if sources is not None and name in ("tests", "std", "selfhost") else None
        if selected is not None:
            sources[name] = selected
        for parent, dirs, files in _walk(folder):
            if name == "tools":
                dirs.clear()
                files = [entry for entry in files if Path(entry.name).match("direct_*.py")]
            # Test projects can import a main from a sibling package or custom source directory.
            if name == "tests" and any(normcase(entry.name) == "qq.toml" for entry in files):
                project = True
            if name == "project" and parent == root:
                covered = {p for _, p, _ in suites}
                if project or any(normcase(entry.name) == "qq.toml" for entry in files):
                    dirs[:] = [entry for entry in dirs if entry.name != ".git" and Path(entry.path) not in covered]
                else:
                    dirs.clear()
            relative = parent.relative_to(folder).as_posix()
            prefix = f"{name}/" if relative == "." else f"{name}/{relative}/"
            for entry in files:
                # Directory links can redirect imports even when their names have no extension.
                if entry.is_symlink():
                    add(prefix + entry.name + "/", os.fsencode(os.readlink(entry.path)))
                    continue
                # Hash possible imports under host case rules. The test walker selects literal .qq files.
                filename = normcase(entry.name)
                if not (filename.endswith(suffixes) or filename in ("qq.toml", "qq.lock")):
                    continue
                if entry.is_file(follow_symlinks=False):
                    path = Path(entry.path)
                    add(prefix + entry.name, path.read_bytes())
                    if selected is not None and entry.name.endswith(".qq"):
                        selected.append(path)
    return digest.hexdigest()


def _query(compiler, child, command, *args):
    p = subprocess.run([compiler, command, *args], env=child, capture_output=True, timeout=30)
    if p.returncode and not (command == "sym" and p.returncode == 1 and not p.stderr):
        detail = (p.stderr or p.stdout).decode(errors="replace")
        raise ValueError(f"{command} exited {p.returncode}: {detail}")
    raw = p.stdout
    if rb"\u00" in raw and os.name == "posix":
        # sym and sigs emit UTF-8 literally and escape invalid bytes. Recover those bytes
        # before JSON decoding so we reopen the defining file. Skip escaped backslashes.
        raw = re.sub(rb"\\\\|\\u00([89a-f][0-9a-f])", lambda m: rb"\udc" + m[1] if m[1] else m[0], raw)
    data = json.loads(raw, object_pairs_hook=unique_fields)
    if p.returncode:
        if data == {"ok": False, "err": "not found", "query": "main"} and data["ok"] is False:
            return []
        raise ValueError(f"main lookup failed: {data}")
    if not data:
        raise ValueError(f"empty {command} response")
    return data


def _source_path(text):
    return Path(os.fsdecode(text.encode("utf-8", "surrogateescape")))


def has_main(compiler, source, child):
    # A package-private main can arrive through an implicit or transitive import.
    # sym uses the ordinary loader and distinguishes methods, but includes generic functions.
    matches = _query(compiler, child, "sym", "main", "--json", source.absolute())
    locations = Counter()
    for match in matches if isinstance(matches, list) else [matches]:
        name, kind, line = match["sym"], match["kind"], match["line"]
        if (type(line) is not int or line < 1 or not isinstance(match["file"], str) or not match["file"]
                or not isinstance(name, str) or not (name.endswith(".main") if kind == "method" else name == "main")
                or kind not in ("fn", "method", "extern", "const", "global", "struct", "enum", "type", "iface")):
            raise ValueError("invalid main symbol")
        if kind != "fn":
            continue
        path = _source_path(match["file"])
        if path.is_relative_to("std"):
            path = Path(child["QQ_STD"]) / path.relative_to("std")
        # Local package paths can contain .. while sigs reports the resolved path.
        locations[path.resolve(strict=True), line] += 1
    if not locations:
        return False
    # Parse the defining files directly. The checked API listing omits private functions.
    files = sorted({path for path, _ in locations})
    modules = _query(compiler, child, "sigs", "--no-deps", "--json", "--lines", *files)["modules"]
    if not isinstance(modules, list) or len(modules) != len(files):
        raise ValueError("incomplete entry signatures")
    entry = False
    for module in modules:
        for fn in module["fns"]:
            if fn["name"] != "main":
                continue
            params = fn.get("type_params", [])
            if (type(fn["line"]) is not int or not isinstance(params, list)
                    or not all(isinstance(p, str) and p for p in params)):
                raise ValueError("invalid entry signature")
            locations[_source_path(module["file"]), fn["line"]] -= 1
            if not params:
                entry = True
    if any(locations.values()):
        raise ValueError("entry signatures disagree with symbols")
    return entry


def isolation_filter(titles, label, windows):
    # The compiler compares bytes. A JSON name can lose that spelling.
    matches = [raw for name, raw in titles if name == label]
    if len(matches) != 1:
        return None
    title = matches[0]
    if windows and not title.isascii():
        text = title.decode("utf-8", "surrogateescape")
        parts = [part.encode() for part in re.split("[\0\udc80-\udcff]", text)]
        # The Windows driver converts arguments to the active code page. Prefer portable bytes.
        parts.extend(re.split(rb"[\0\x80-\xff]+", title))
    else:
        parts = title.split(b"\0")
    # NUL cannot be passed in an argument. A longer fragment may also occur in a sibling.
    for part in sorted(parts, key=lambda p: (windows and p.isascii(), len(p)), reverse=True):
        if part and all(part not in other for name, other in titles if name != label):
            return part.decode() if windows else os.fsdecode(part)
    return None
