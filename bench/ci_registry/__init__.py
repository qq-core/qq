"""Declare CI_SUITE in bench/test_*.py to run that file under its own name.

Use "sh" for --qq, "qqc" for --qqc, "both" for both flags, "pair" for
--stage0 and --selfhost, or () for no options. A tuple such as ("sh",
"--std", "std") appends fixed arguments. Keep variants in suites(c).
"""
import ast
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
import sys
from typing import NamedTuple

DIGEST_TARGETS = "interp-sh,interp-s0,c11,native,x86_64-linux,aarch64-linux,riscv64-linux,wasm32"

# Catch missing or truncated domains after the migration. Adding suites needs no central edit.
_MIN_SUITES = {
    "backends": 133,
    "compiler_cases": 38,
    "dx": 32,
    "fs_exec": 1,
    "mir_abi": 9,
    "packages": 55,
    "qq_profile": 6,
    "safety": 20,
    "scfg": 69,
    "scfg_cases": 28,
    "standalone": 231,
    "stdlib": 26,
    "tooling": 28,
    "verify_programs": 7,
}


class Variant(NamedTuple):
    script: str
    args: tuple[str, ...]
    check: Callable[[], None]


class Registry:
    def __init__(self, qq: str, qqc: str, tmp: Path):
        self.qq, self.qqc, self.tmp = qq, qqc, tmp
        self.sh = ("--qq", qq)
        self.both = (*self.sh, "--qqc", qqc)
        self.pair = ("--stage0", qqc, "--selfhost", qq)
        self.report = tmp / "soundness.json"
        self.variants: dict[str, Variant] = {}

    def fixture(self, name: str) -> Variant:
        return Variant("test_stdlib_inline", (*self.both, "--fixture", name), lambda: None)

    def _declared(self, bench: Path):
        options = {"sh": self.sh, "qqc": ("--qqc", self.qqc), "both": self.both, "pair": self.pair}
        for path in sorted(bench.glob("test_*.py")):
            source = path.read_bytes()
            if b"CI_SUITE" not in source:
                continue
            tree = ast.parse(source, filename=str(path))
            # Never import a test to discover its flags. A conditional or repeated
            # assignment would let the declared job differ from the one we run.
            writes = [n for n in ast.walk(tree) if isinstance(n, ast.Name)
                      and n.id == "CI_SUITE" and isinstance(n.ctx, ast.Store)]
            if not writes:
                continue
            declaration = [n for n in tree.body if (isinstance(n, ast.Assign) and n.targets == writes)
                           or (isinstance(n, ast.AnnAssign) and [n.target] == writes)]
            if len(writes) != 1 or len(declaration) != 1:
                raise ValueError(f"{path.name}: expected one top-level CI_SUITE assignment")
            node = declaration[0].value
            parts = node.elts if isinstance(node, ast.Tuple) else [node]
            if not all(isinstance(x, ast.Constant) and isinstance(x.value, str) for x in parts):
                raise ValueError(f"{path.name}: CI_SUITE requires literal strings or ()")
            args = [x.value for x in parts]
            if args and args[0] not in options:
                raise ValueError(f"{path.name}: unknown CI_SUITE compiler {args[0]!r}")
            yield path, (path.stem, (*options[args[0]], *args[1:]) if args else ())

    def _registered(self, directory: Path):
        files = sorted(p for p in directory.glob("*.py") if p.name != "__init__.py")
        missing = _MIN_SUITES.keys() - {p.stem for p in files}
        if missing:
            raise ValueError(f"missing registry modules: {sorted(missing)}")
        for path in files:
            if not path.is_file() or not path.stem.isidentifier():
                raise ValueError(f"invalid registry module: {path}")
            domain = import_module(f".{path.stem}", __name__)
            minimum = _MIN_SUITES.get(path.stem, 1)
            if path.stem == "qq_profile":
                tools = domain.profile_tools()
                minimum += sum(tools)
                rows = domain.suites(self, tools=tools)
            else:
                rows = domain.suites(self)
            if not isinstance(rows, list) or not rows:
                raise ValueError(f"{path.name}: expected a nonempty suite list")
            if len(rows) < minimum:
                raise ValueError(f"{path.name}: expected at least {minimum} suites")
            for row in rows:
                yield path, row
        yield from self._declared(directory.parent)

    def discover(self, jobs: dict[str, list[str]]) -> None:
        directory = Path(__file__).parent
        for path, row in self._registered(directory):
            if not isinstance(row, (list, tuple)) or len(row) != 2:
                raise ValueError(f"{path.name}: invalid suite entry {row!r}")
            name, opts = row
            if not isinstance(name, str) or not name.isidentifier():
                raise ValueError(f"{path.name}: invalid suite name {name!r}")
            if name in jobs or name in ("verify_marks", "examples", "STABILITY"):
                raise ValueError(f"{path.name}: duplicate suite {name}")
            stem = name
            if isinstance(opts, Variant):
                if not isinstance(opts.script, str) or not opts.script.isidentifier() or not callable(opts.check):
                    raise ValueError(f"{path.name}: invalid variant for {name}")
                self.variants[name] = opts
                stem, opts = opts.script, opts.args
            if not isinstance(opts, (list, tuple)) or not all(isinstance(x, str) for x in opts):
                raise ValueError(f"{path.name}: invalid arguments for {name}")
            if opts.count(self.qq) > 1 or opts.count(self.qqc) > 1:
                raise ValueError(f"{path.name}: repeated compiler argument for {name}")
            script = f"bench/{stem}.py"
            if not (directory.parent / f"{stem}.py").is_file():
                raise ValueError(f"{path.name}: missing {script}")
            jobs[name] = [sys.executable, script, *opts]
        missing = {"test_sdk_catalog_path", "test_sdk_configured_path"} - jobs.keys()
        if missing:
            raise ValueError(f"missing SDK path checks: {sorted(missing)}")
        for name, variant in self.variants.items():
            if variant.script not in jobs or variant.script in self.variants:
                raise ValueError(f"{name}: missing base suite {variant.script}")
