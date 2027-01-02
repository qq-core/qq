"""Check command names, aliases, help output and error exits for both compiler CLIs."""
import argparse
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check_codegen_help(pages):
    blocks = []
    for cmd in ("build", "run"):
        page = pages[cmd]
        synopsis = page.splitlines()[0]
        for flag in (b"-g", b"--debug", b"--profile", b"--strip-traps"):
            assert flag in synopsis, (cmd, flag, synopsis)
        block = page.split(b"\nDebug and profiling\n", 1)[1]
        for note in (b"-g and --profile limit tail-call optimization",
                     b"-t native compiles the generated C as one translation unit"):
            if note not in block:
                raise AssertionError((cmd, note))
        blocks.append(block)
    build, run = blocks
    assert build == run and b"defaults to -O2, or -O3 in release mode" in build, blocks
    assert b"An explicit -O level takes precedence" in build and b"-O0" not in build, build
    profile, = (line for line in pages["run"].splitlines() if line.startswith(b"--profile supports "))
    assert b"riscv64-linux" in profile and b"x86_64-windows" not in profile, profile
    for name in (b"rv64-linux", b"x86_64-windows", b"x64-windows", b" pe ", b"requires Windows"):
        assert name in pages["run"], name


SEED_BUILD_TARGETS = {"native", "c11"}


def target_names(page):
    names = re.search(r"^Targets\n((?:  [^\n]+\n)+)", page.decode(), re.M)
    if not names:
        raise AssertionError("missing target list")
    return {item.partition(" (")[0].strip() for item in names[1].split(",")}


def check_target_docs(pages, diagnostic):
    """Compare the target list and verified test modes with both manuals."""
    spec = (ROOT / "SPEC.md").read_text(encoding="utf-8")
    targets = spec.split("## Compilers & Targets\n", 1)[1].split("### Verifying output\n", 1)
    supported = target_names(pages["build"])
    labels = re.findall(r"^- \*\*(.+?)\*\*", targets[0], re.M)
    documented = set(re.findall(r"`([\w-]+)`", " ".join(labels)))
    if missing := supported - documented:
        raise AssertionError(("missing build targets in SPEC.md", missing))

    bootstrap = spec.partition("### Bootstrap compiler\n")[2].partition("\n### ")[0]
    listed = set(re.findall(r"`([\w-]+)`", bootstrap))
    if missing := supported - SEED_BUILD_TARGETS - listed:
        raise AssertionError(("missing delegated targets in SPEC.md", missing))

    test = pages["test"].decode()
    modes = test.split("[-t ", 1)[1].split("]", 1)[0].split("|")
    verification, = (line for line in test.splitlines() if line.startswith("--verify-output "))
    if "WebAssembly" not in verification:
        raise AssertionError(verification)
    raw = set(re.findall(r"\b[\w-]+-raw\b", diagnostic.decode()))
    if not raw:
        raise AssertionError(diagnostic)
    receipts = (ROOT / "STABILITY.md").read_text(encoding="utf-8").split("### Build receipts\n", 1)[1]
    for name, section in (("SPEC.md", targets[1]), ("STABILITY.md", receipts)):
        text = section.split("\n### ", 1)[0]
        listed = set(re.findall(r"`([\w-]+-raw)`", text))
        if raw != listed:
            raise AssertionError((name, "raw verification targets", raw, listed))
        tests = [part for part in text.split("\n\n") if "qq test " in part and "--verify-output" in part]
        for mode in ("wasm32", "web"):
            if mode not in modes or not any(f"`-t {mode}`" in part for part in tests):
                raise AssertionError((name, "qq test --verify-output", mode))


def check_command_forms(advertised, pages):
    """Match each help synopsis to the command's forms in the reference."""
    spec = (ROOT / "SPEC.md").read_text(encoding="utf-8")
    forms = spec.partition("\n### Command forms\n")[2].partition("\n## ")[0]
    option = re.compile(r"(?<![\w-])--?[A-Za-z][\w-]*")
    documented = {}
    for line in forms.splitlines():
        if line.startswith("- `qq "):
            form = line.split("`")[1]
            for name in form.split()[1].split("|"):
                documented.setdefault(name, set()).update(option.findall(form))
    if missing := advertised.keys() - documented.keys():
        raise AssertionError(("missing from SPEC.md command forms", sorted(missing)))

    for name in sorted(set(advertised.values())):
        flags = set()
        for line in pages[name].decode().splitlines():
            if not line.startswith(("usage:", "  ")):
                break
            flags.update(option.findall(line))
        if missing := flags - documented[name]:
            raise AssertionError(("missing options in SPEC.md", name, sorted(missing)))


def check_help(qq, work, *, seed=False):
    """Check successful help on stdout and usage errors on stderr."""
    env = dict(os.environ, HOME=str(work), USERPROFILE=str(work),
               QQ_CACHE=str(work / "cache"), QQ_STD=str(ROOT / "std"))

    def run(*args, status=0, json_error=False):
        result = subprocess.run([str(qq), *args], env=env, capture_output=True, timeout=15)
        expected, other = result.stdout, result.stderr
        if status and not json_error:
            expected, other = other, expected
        if result.returncode != status or not expected or other:
            raise AssertionError((args, result))
        return result

    def usage_error(*args):
        report = json.loads(run(*args, status=2, json_error=True).stdout)
        error, = report["errors"]
        if report["ok"] is not False or (error["code"], error["file"]) != ("E001", "<input>"):
            raise AssertionError((args, report))
        return error["msg"]

    bad = '--bad"flag'
    queries = () if seed else ("map", "std", "sym", "refs", "impact", "context")
    for cmd in ("check", "sigs", *queries):
        plain = run(cmd, bad, "--", "--json", status=2).stderr.decode().rstrip()
        if bad not in plain or usage_error(cmd, bad, "--json") != plain or usage_error(cmd, "--json", bad) != plain:
            raise AssertionError((cmd, plain))

    if not seed:
        for cmd, flag in (("sym", "--count"), ("refs", "--dense"), ("impact", "--full"), ("context", "--count")):
            missing = usage_error(cmd, "--json")
            unknown = usage_error(cmd, "f", flag, "--json")
            if not missing.startswith(f"usage: qq {cmd} <Name>") or unknown != f"qq {cmd}: unknown flag {flag}":
                raise AssertionError((cmd, missing, unknown))
        for flags, msg in ((("--limit",), "missing value for --limit"), (("--limit", "many"), "invalid --limit"),
                           (("-b", "3"), "--bytes needs at least 4 bytes"),
                           (("--bytes", "4"), "--bytes cannot be combined with --json")):
            actual = usage_error("context", "--json", "f", *flags)
            if actual != "qq context: " + msg:
                raise AssertionError((flags, actual))

    # Check levels before loading any files, including when a valid level follows.
    for cmd in ("build", "run", "test"):
        for level in ("-Ofast", "-O4", "-O2extra"):
            error = run(cmd, level, "-O2", str(work / "missing.qq"), status=2).stderr
            if level.encode() not in error:
                raise AssertionError((cmd, level, error))
    program = work / "args.qq"
    program.write_text("main() uses io: io.println(os.argv(1))\n", encoding="utf-8")
    for level in ("-O0", "-O1", "-O2", "-O3", "-Os", "-Oz"):
        result = run("run", "-t", "interp", level, "--release", str(program), "--", "-Ofast")
        if result.stdout != b"-Ofast\n":
            raise AssertionError(result)

    # Timing output must leave signatures on stdout byte-for-byte unchanged.
    source = work / "timed.qq"
    source.write_text("pub twice(n uint) uint: n+n\n", encoding="utf-8")
    expected = run("sigs", "--json", str(source)).stdout
    timed = subprocess.run([str(qq), "sigs", "--json", "--timings", str(source)], env=env, capture_output=True, timeout=15)
    if timed.returncode or timed.stdout != expected or not all(k in timed.stderr for k in (b"check=", b"emit=", b"total=")):
        raise AssertionError(timed)

    if seed:
        run("sigs", "--jsonl", status=2)
        stream = run("check", bad, "--jsonl", status=2, json_error=True)
        if json.loads(stream.stdout)["code"] != "E001":
            raise AssertionError(stream)

    top = run().stdout
    assert top.startswith(b"qq ")
    for args in [("-h",), ("--help",), ("help",)]:
        assert run(*args).stdout == top

    for args in (("-h", "check"), ("--help", "--bogus"), ("help", "check", "extra"),
                 ("help", "api", "--bogus"), ("help", "--help", "extra")):
        bad_help = run(*args, status=2)
        if bad_help.stderr != b"usage: qq help [cmd]\n":
            raise AssertionError(bad_help)

    version = run("version").stdout
    for spelling in ("version", "-V", "--version"):
        for suffix in ((), ("-h",), ("--help",)):
            if run(spelling, *suffix).stdout != version:
                raise AssertionError((spelling, suffix))
        for suffix in (("--bogus",), ("--json",), ("extra",), ("--help", "extra"), ("extra", "-h")):
            result = run(spelling, *suffix, status=2)
            if result.stderr != b"usage: qq version\n":
                raise AssertionError(result)

    unknown = run("__unknown_command__", status=2)
    assert b"unknown" in unknown.stderr and top in unknown.stderr
    api_hint = b"Use qq doc --compact <module...>.\n"
    prefix = b"qqc: unknown subcommand" if seed else b"qq: unknown command"
    retired = prefix + b" 'api'. " + api_hint
    for args in [("api", "std/fs", "std/http"), ("api", "--help"), ("api", "--", "--help")]:
        assert run(*args, status=2).stderr == retired
    if seed:
        assert run("help", "api").stdout == api_hint
        for name in ("", "__unknown_command__"):
            bad = run("help", name, status=2)
            if bad.stderr != f"qq help: unknown command '{name}'\n".encode():
                raise AssertionError(bad)
        return
    assert run("help", "api", status=2).stderr == retired
    commands = ("build run test t d check c sigs s explain sym find std impact refs context x "
                "map m verify v ownership cost safety audit doc fmt view init serve lsp update get "
                "add rm sync tidy list pkg-verify pkg-audit cache info vendor why version guide bench "
                "doctor lint refactor").split()
    advertised = {"help": "help"}
    for row in top.decode().splitlines()[1:]:
        for item in row.split(" | "):
            # Multiple aliases can share a command, as in t=test and d=test.
            spellings = item.split()[0].split("=")
            assert len(spellings) <= 2 and all(spellings) and len(set(spellings)) == len(spellings), item
            first, target = spellings[0], spellings[-1]
            assert first not in advertised, ("duplicate command or alias", item)
            assert advertised.get(target, target) == target, ("alias chain", item)
            advertised[first] = advertised[target] = target
    assert set(commands) <= advertised.keys(), set(commands) - advertised.keys()
    pages = {cmd: run("help", cmd).stdout for cmd in advertised}
    check_command_forms(advertised, pages)
    check_codegen_help(pages)
    rejected = run("build", "-t", "native", "--verify-output", "-o", str(work / "out"),
                   str(ROOT / "examples/hello.qq"), status=2)
    check_target_docs(pages, rejected.stderr)
    summary, = (row for row in top.splitlines() if row.startswith(b"profile "))
    for usage in (summary, pages["profile"].splitlines()[0]):
        if b"[--save PATH]" not in usage or b"[--allocations|--folded PATH]" not in usage:
            raise AssertionError(("profile capture options", usage))
    for cmd, canonical in advertised.items():
        explicit = pages[cmd]
        if canonical == "get":
            canonical = "add"
        assert pages[canonical] == explicit, (cmd, canonical)
        usage = explicit.splitlines()[0].split()
        assert (len(usage) >= 3 and usage[:2] == [b"usage:", b"qq"]
                and canonical.encode() in usage[2].split(b"|")), (cmd, usage)
        expected = run("version").stdout if cmd == "version" else explicit
        for flag in ("-h", "--help"):
            assert run(cmd, flag).stdout == expected, (cmd, flag)

    samples = (line.strip().removeprefix("ex: ") for line in pages["map"].decode().splitlines())
    example, = (line for line in samples if line.startswith("qq map "))
    graph = subprocess.run(
        [str(qq), *shlex.split(example)[1:]], cwd=ROOT, env=env, capture_output=True, timeout=15,
    )
    assert graph.returncode == 0 and not graph.stderr, graph
    assert graph.stdout.startswith(b"flowchart ") and b" --> " in graph.stdout, graph.stdout

    assert run("__unknown_command__", "--", "--help", status=2).stderr == unknown.stderr
    for args in [("help", "__unknown_command__"), ("__unknown_command__", "--help"), ("help", ""),
                 ("check", "--unknown-flag"), ("sigs", "--unknown-flag"), ("build", "--target")]:
        run(*args, status=2)
    check_help_values(run, pages)
    check_package_commands(run, pages)


def check_package_commands(run, pages):
    operands = {"add": "<spec>...", "rm": "<name>", "info": "<name>", "cache": "[dir|path|ls|clean]"}
    probes = {"--as": ["units"], "--dev": [], "--dry-run": [], "--locked": [], "--allow-effects": ["alloc"]}
    for cmd in ("add", "get", "rm", "sync", "tidy", "list", "pkg-verify", "cache", "info"):
        name = "add" if cmd == "get" else cmd
        page = pages[cmd].decode()
        usage = page.splitlines()[0]
        prefix = f"usage: qq {name} {operands.get(name, '')}".rstrip()
        if usage.partition(" [--")[0] != prefix or "[--json]" not in usage:
            raise AssertionError((cmd, usage))
        flags = set(re.findall(r"--[a-z-]+", usage))
        # Stop at a known bad flag before loading a project or changing its dependencies.
        for flag, values in probes.items():
            result = run(cmd, "--json", flag, *values, "--stop", status=1, json_error=True)
            error = json.loads(result.stdout).get("err")
            if error != "bad_flag:" + ("--stop" if flag in flags else flag):
                raise AssertionError((cmd, flag, error, usage))
        example, = (line.strip() for line in page.splitlines() if line.strip().startswith("ex: "))
        if not example.startswith(f"ex: qq {name} ") or set(re.findall(r"--[a-z-]+", page)) - flags:
            raise AssertionError(page)
    bad = run("cache", "other", "--json", status=2, json_error=True)
    if json.loads(bad.stdout).get("err") != "usage: cache " + operands["cache"]:
        raise AssertionError(bad)
    if run("cache", "path").stdout != run("cache", "dir").stdout:
        raise AssertionError("cache directory aliases disagree")


def check_help_values(run, pages):
    """Consume option values before interpreting a help flag or separator."""
    for args in (("check", "--stack-limit", "--help"), ("c", "--export", "-h"),
                 ("build", "-o", "--help", "--bad"), ("run", "--target", "-h"),
                 ("dap", "--adapter", "--help"), ("dap", "--formatters", "-h", "--adapter", "bad"),
                 ("test", "--affected", "--", "--help"), ("lint", "--export", "-h"),
                 ("build", "--export", "--", "-h"), ("run", "-L", "--", "--help")):
        result = run(*args, status=2)
        if result.returncode != 2 or not result.stderr or result.stdout:
            raise AssertionError(result)
    for args in (("build", "-o", "--", "--help"), ("dap", "--adapter", "gdb", "-h"),
                 ("test", "-k", "--", "--help"), ("check", "--stack-limit", "+8", "-h")):
        if run(*args).stdout != pages[args[0]]:
            raise AssertionError(args)


def check_tooling_forwarding(pure, seed, root, run):
    for code, hints in (
        ("E122", ("return owned data", "Call the target directly", "'Fn' closure")),
        ("E123", ("'opt.take(&obj.field)' from 'std/opt'", "'mem.replace(p, next)' from 'std/mem'", "live slot")),
    ):
        args = ("explain", code, "--json")
        explanation = run(pure, *args)
        assert explanation[0] == 0 and not explanation[2], explanation
        assert run(seed, *args) == explanation
        report = json.loads(explanation[1])
        assert report["code"] == code and report["level"] == "error", report
        action = report["action"]
        if not all(hint in action for hint in hints) or (code == "E123" and "drop_val(" in action):
            raise AssertionError(report)

    empty_path = dict(os.environ, PATH=str(root / "missing tools"))
    doctor = run(pure, "doctor", "--json", env=empty_path)
    assert doctor[0] == 1 and not doctor[2], doctor
    report = json.loads(doctor[1])
    assert report["ok"] is False and set(report["tools"]) == {"clang", "git", "wasmtime", "curl"}, report
    assert run(seed, "doctor", "--json", env=empty_path) == doctor

    child = root / "bench child.py"
    child.write_text("import sys\nraise SystemExit(0 if sys.argv[1:] == ['--help', 'two words'] else 7)\n")
    args = ("bench", "--json", "--warmup", "0", "--runs", "1", "--",
            sys.executable, child, "--help", "two words")
    for driver in (pure, seed):
        status, out, err = run(driver, *args)
        assert status == 0 and not err, (driver, status, out, err)
        report = json.loads(out)
        assert report["ok"] is True and report["runs"] == 1 and len(report["samples_ns"]) == 1, report

    top = run(seed, "--help")[1]
    for command in ("doctor", "bench"):
        assert f"qq {command} ".encode() in top, top
        expected = run(pure, "help", command)
        assert run(seed, command, "--help") == expected, command


def check_seed_codegen(pure, seed, root, run):
    import re
    from itertools import takewhile

    usage = run(seed, "--help")[1]
    rows = [line.strip() for line in usage.splitlines()]
    delegated = ("refs", "context", "find", "std", "audit", "safety", "map", "verify", "doc", "api-check", "fmt")
    required = {"api-check": b"--baseline", "fmt": b"--write", "doc": b"--bytes"}
    for cmd in delegated:
        page = run(pure, "help", cmd)
        prefix = f"qq {cmd} ".encode()
        if page[0] or page[2] or not page[1].startswith(b"usage: " + prefix):
            raise AssertionError((cmd, page))
        # Keep multi-line forms and continuations, omitting the alias legend.
        forms = []
        for line in page[1].splitlines():
            if line.startswith((b"usage: ", b"       " + prefix)):
                forms.append(line.strip().removeprefix(b"usage: ").partition(b"   ")[0])
            elif line.startswith(b"  ["):
                forms[-1] += b" " + line.strip().partition(b"   ")[0]
            else:
                break
        commands = [row for row in rows if row.startswith(prefix)]
        if cmd in required and required[cmd] not in b" ".join(forms):
            raise AssertionError((cmd, required[cmd], forms))
        if commands != [form + b" (via bin/qq)" for form in forms]:
            raise AssertionError(("delegated usage", cmd, forms, commands))
        for args in (("help", cmd), (cmd, "-h"), (cmd, "--help")):
            if run(seed, *args) != page:
                raise AssertionError(args)
    for cmd in (b"qqc ir ", b"qqc check --jsonl", b"qqc build -t native|c11 --json", b"qqc test -t native|interp --jsonl"):
        if not any(row.startswith(cmd) for row in rows):
            raise AssertionError((cmd, usage))
    for row in rows:
        if row.startswith(b"qq ir ") or (row.startswith((b"qq test ", b"qq check ")) and b"--jsonl" in row):
            raise AssertionError(row)
        if row.startswith(b"qq build ") and (b"--json" in row or (b"--export" in row and b"native" in row)):
            raise AssertionError(row)

    # Compare target sets and long options with the installed driver's help.
    def targets(row):
        return set(row.decode().split("[-t ", 1)[1].split("]", 1)[0].split("|"))

    def options(text):
        return set(re.findall(rb"--[a-z][a-z-]*", text))

    for cmd in ("build", "run", "test"):
        page = run(pure, "help", cmd)[1]
        synopsis = b" ".join(takewhile(lambda line: line.startswith((b"usage:", b"  [")), page.splitlines()))
        commands = [row for row in rows if row.startswith(f"qq {cmd} ".encode())]
        # Matching option sets can still omit the same accepted flag in both drivers.
        for form in (synopsis, commands[0]):
            if b"[--cpu=ISA|--cpu=host]" not in form:
                raise AssertionError((cmd, form))
        advertised = targets(synopsis) if cmd == "test" else target_names(page)
        actual = targets(commands[0])
        flags = options(synopsis) ^ options(b" ".join(commands))
        if actual != advertised or flags:
            raise AssertionError((cmd, actual ^ advertised, flags))

    example = root / "output.qq"
    example.write_text("total() int: 27\nmain() int: total()\n", encoding="utf-8")
    # A receipt or verification flag would select the installed driver on its own.
    args = ("build", "-t", "thumbv7em-raw", example)
    expected = run(pure, *args)
    actual = run(seed, *args)
    if expected[0] != 2 or b"requires --freestanding" not in expected[2] or actual != expected:
        raise AssertionError((expected, actual))
    target = root / "output.c"
    code, out, err = run(seed, "build", "-t", "c11", "--json", "-o", target, example)
    if code or err or json.loads(out)["bytes"] != target.stat().st_size:
        raise AssertionError((code, out, err))
    for driver in (pure, seed):
        code, out, err = run(driver, "build", "-t", "wasm32", "--export", "total", "-o", root / "output.wasm", example)
        if code or err:
            raise AssertionError((code, out, err))


def check_stage0_topics(qq, qqc, root):
    package = root / "install"
    suffix = ".exe" if os.name == "nt" else ""
    pure = package / "bin" / f"qq{suffix}"
    seed = package / "target" / "release" / f"qqc{suffix}"
    sdk = package / "std"
    sdk.mkdir(parents=True)
    shutil.copy2(ROOT / "std" / "math.qq", sdk)
    for source, destination in ((qq, pure), (qqc, seed)):
        destination.parent.mkdir(parents=True)
        shutil.copy2(source, destination)

    def run(exe, *args, env=None):
        result = subprocess.run([exe, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=15)
        return result.returncode, result.stdout, result.stderr

    for topic, command in (("doc", "doc"), ("guide", "guide"), ("verify", "verify"),
                           ("v", "verify"), ("lint", "lint"),
                           ("doctor", "doctor"), ("bench", "bench")):
        direct = run(pure, "help", topic)
        assert direct[0] == 0 and not direct[2], direct
        assert direct[1].startswith(f"usage: qq {command} ".encode()), direct
        forwarded = run(seed, "help", topic)
        assert forwarded == direct, (topic, forwarded)

    usage = run(seed, "--help")[1]
    for cmd in ("dap", "profile", "check", "sigs", "init", "test", "build", "run"):
        if f"qq {cmd} ".encode() not in usage:
            raise AssertionError(f"missing {cmd} in seed usage")
        page = run(pure, "help", cmd)
        if page[0] or page[2] or not page[1].startswith(f"usage: qq {cmd} ".encode()):
            raise AssertionError((cmd, page))
        for args in (("help", cmd), (cmd, "-h"), (cmd, "--help")):
            actual = run(seed, *args)
            if actual != page:
                raise AssertionError((args, actual))

    for topic in ("std", "s", "lsp", "ownership", "why", "version", "help", "dapx", ""):
        direct = run(pure, "help", topic)
        expected = 2 if topic in ("dapx", "") else 0
        if direct[0] != expected or run(seed, "help", topic) != direct:
            raise AssertionError((topic, direct))
    for suffix in (("--bogus",), ("extra",), ("--help", "extra"), ("extra", "-h"), ("--", "-h")):
        for exe in (pure, seed):
            reply = run(exe, "lsp", *suffix)
            if reply != (2, b"", b"usage: qq lsp\n"):
                raise AssertionError((exe, suffix, reply))

    invalid = ("dap", "--adapter", "unknown")
    bad = run(pure, *invalid)
    if bad[0] != 2 or run(seed, *invalid) != bad:
        raise AssertionError((invalid, bad))
    for cmd in ("build", "run"):
        page = run(pure, "help", cmd)
        for target in ("rv64-linux", "x86_64-windows"):
            assert run(seed, cmd, "-t", target, "--help") == page, (cmd, target)

    check_seed_codegen(pure, seed, root, run)

    def init_usage():
        for flags in (("--help", "--json"), ("--json", "-h")):
            code, out, err = run(seed, "init", *flags)
            if code != 2 or err:
                raise AssertionError((flags, code, out, err))
            row = json.loads(out)
            if row["ok"] is not False or not row["err"].startswith("usage: qqc init "):
                raise AssertionError((flags, row))

    def check_operands(driver):
        # An option missing its value must keep the command's machine-readable error.
        for flag, value, msg in (("--export", "--", "missing value for --export"),
                                 ("--export", "", "missing value for --export"),
                                 ("--export", "-h", "missing value for --export"),
                                 ("--stack-limit", "--", "invalid --stack-limit '--' (expected unsigned bytes)")):
            for mode in (("--json", "--jsonl") if driver == seed else ("--json",)):
                args = ("check", mode, flag, value, "--help")
                code, out, err = run(driver, *args)
                if code != 2 or err:
                    raise AssertionError((args, code, out, err))
                row = json.loads(out)
                if mode == "--json":
                    if row["ok"] is not False:
                        raise AssertionError(row)
                    row, = row["errors"]
                if row["code"] != "E001" or row["msg"] != "qq check: " + msg:
                    raise AssertionError((args, row))
        for args in (("build", "-o", "--", "--help"), ("test", "-k", "--", "-h"),
                     ("check", "--dead", "--export", "name", "--help")):
            if run(driver, *args) != run(driver, "help", args[0]):
                raise AssertionError(args)

    init_usage()
    check_operands(pure)
    check_operands(seed)
    check_tooling_forwarding(pure, seed, root, run)
    supported = target_names(run(pure, "help", "build")[1])
    pure.unlink()
    # A bad flag stops before code generation and keeps the dispatch decision visible.
    for target in sorted(supported):
        code, out, err = run(seed, "build", "-t", target, "--bogus")
        delegated = b"'build' is implemented in pure qq" in err
        if code != 2 or out or delegated != (target not in SEED_BUILD_TARGETS):
            raise AssertionError((target, code, out, err))
    init_usage()
    check_operands(seed)
    native = run(seed, "help", "check")
    assert native[0] == 0 and not native[2] and native[1] == run(seed, "--help")[1], native
    assert b"--safety-cfg-" not in native[1], native
    for args in (("check", "-h"), ("ir", "--help"), ("build", "-t", "native", "--help")):
        if run(seed, *args) != native:
            raise AssertionError(args)
    source = root / "args.qq"
    source.write_text('main() int uses io: if arg(1)=="--help": 31 else: 32\n', encoding="utf-8")
    actual = run(seed, "run", "-t", "interp", source, "--", "--help")
    if actual != (31, b"", b""):
        raise AssertionError(actual)
    for args in (("test", "-k", "--help"), ("build", "-o", "--help")):
        actual = run(seed, *args)
        if not actual[0] or actual[1] == native[1]:
            raise AssertionError((args, actual))
    for args, command in ((("help", "dap"), "dap"), (("dap", "-h"), "dap"),
                          (("help", "doc"), "doc"), (("doctor", "--json"), "doctor"),
                          (("bench", "--help"), "bench")):
        missing = run(seed, *args)
        if missing[0] != 2 or missing[1] or f"'{command}' is implemented in pure qq".encode() not in missing[2]:
            raise AssertionError((args, missing))


def check_help_pair(qq, qqc, root):
    if qq is not None and qqc is not None:
        check_stage0_topics(qq.resolve(), qqc.resolve(), root)
    for compiler, seed in ((qq, False), (qqc, True)):
        if compiler is not None:
            work = root / ("help_stage0" if seed else "help")
            work.mkdir()
            check_help(compiler.resolve(), work, seed=seed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        check_help_pair(args.qq, args.qqc, Path(directory))
