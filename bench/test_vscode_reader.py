#!/usr/bin/env python3
"""Run the VS Code reading-mode suite against the current selfhost view Wasm."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

import reader_options

ROOT = Path(__file__).resolve().parents[1]
RUNNER = "\n".join([
    "const fs = require('node:fs')",
    "const { checkReader } = require('./test')",
    "checkReader(fs.readFileSync(process.argv[1])).catch(err => {",
    "  console.error(err)",
    "  process.exit(1)",
    "})",
])


# The offline reader has no SDK files. Derive its call shapes from checked signatures.
def result_width(fn):
    ret = fn.get("ret")
    if not ret or ret == "void":
        # Unspecialized generics can infer a result from their body.
        return None if fn.get("type_params") else 0
    if ret.startswith("?"):
        return None
    return tuple_width(ret)


def tuple_width(ret):
    return len(tuple_parts(ret))


def tuple_parts(ret):
    if not ret.startswith("("):
        return [ret]
    depth = 0
    start = 1
    parts = []
    for i, char in enumerate(ret):
        if char in "(<[":
            depth += 1
        elif char in ")>]":
            depth -= 1
        elif depth == 1 and char == ",":
            parts.append(ret[start:i].strip())
            start = i + 1
    return [*parts, ret[start:-1].strip()]


def result_name(fn):
    name = fn.get("ret", "").partition("<")[0]
    return "" if name in fn.get("type_params", ()) else name


def iterator_shapes(modules):
    # A cursor returns an optional from next(). A collection's iter() returns a cursor.
    cursors = {}
    records = {}
    collections = []
    for mod, module in modules.items():
        for record in module.get("structs", []):
            records.setdefault(record["name"], set()).add(mod)
        for fn in module.get("fns", []):
            owner, _, name = fn["name"].rpartition(".")
            if not owner or fn.get("params") or fn.get("errs"):
                continue
            if name == "next" and fn.get("ret", "").startswith("?"):
                item = fn["ret"][1:]
                params = fn.get("type_params", [])
                kind = "0"
                if params == [item]:
                    kind = "VALUE"
                elif len(params) == 1 and item == f"const *{params[0]}":
                    kind = "REF"
                elif len(params) == 1 and item == f"const []{params[0]}":
                    kind = "SLICE"
                cursors[mod, owner] = tuple_width(item), kind
            if name in ("iter", "iter_ref", "into_iter"):
                collections.append((mod, owner, name, fn))
    owners = cursors.copy()
    roles = {}

    def record_role(mod, name, role):
        if roles.setdefault((mod, name), role) != role:
            raise ValueError(f"Conflicting cursor roles for {mod}.{name}")

    for mod, owner, method, fn in collections:
        result = result_name(fn)
        prefix, _, name = result.rpartition(".")
        paths = records.get(name, set())
        if not prefix:
            if mod in paths:
                prefix = mod
            elif len(paths) == 1:
                prefix, = paths
        if (prefix, name) not in cursors:
            continue
        count, kind = cursors[prefix, name]
        if method == "iter":
            params = fn.get("type_params", [])
            forwards = len(params) == 1 and fn["ret"] == f"{result}<{params[0]}>"
            owners[mod, owner] = count, kind if forwards else "0"
        # Map cursors borrow entries. A drain owns the remaining entries.
        if count == 2 and mod in ("map", "owned_map"):
            if method == "iter":
                record_role(mod, owner, "container")
            record_role(prefix, name, "drain" if method == "into_iter" else "cursor")
    return owners, records, roles


def sdk_functions(modules, mod, owners, records):
    functions = [(fn, result_name(fn)) for fn in modules[mod].get("fns", [])]
    forwarded = {}
    for group in modules[mod].get("reexports", []):
        if group["path"].startswith("std/"):
            forwarded.setdefault(group["path"][4:], set()).update(group.get("items", []))
    for target, visible in forwarded.items():
        for name in visible:
            if (target, name) in owners:
                owners[mod, name] = owners[target, name]
        # A reexported type brings its public methods along with it.
        for fn in modules.get(target, {}).get("fns", []):
            if fn["name"].partition(".")[0] in visible:
                # A same-named local type cannot stand in for a hidden return type.
                result = result_name(fn)
                # A method can also return a type defined by the public module itself.
                exposed = result == "str" or result in visible or records.get(result) == {mod}
                functions.append((fn, result if exposed else ""))
    return functions


def grouped(names, render, limit=120):
    # Keep each test complete, including the longest receiver prefix and result.
    group = []
    for name in sorted(names):
        if group and len(render([*group, name])) > limit:
            yield render(group)
            group = []
        group.append(name)
    if group:
        yield render(group)


def cases(prefix, names, value):
    return grouped(names, lambda part: f" if {prefix}name{choices(part)}: return {value}")


def call_test(names):
    if len(names) < 3:
        return f"name{choices(names)}"
    return f'has_name(name,"{" ".join(names)}")'


def dispatch(calls, factories, methods):
    # Each call has one width and at most one receiver. Group names with the same result.
    widths = {(m, o, n): w for (m, o, w), names in calls.items() for n in names}
    keys = {(m, o, n): k for (m, o, k), names in factories.items() for n in names}
    groups = {}
    for fn in sorted(widths.keys() | keys.keys()):
        mod, owner, name = fn
        if bool(owner) != methods:
            continue
        result = f"({widths.get(fn, 'NO')},{keys.get(fn, 0)})"
        groups.setdefault((mod, owner, result), []).append(name)
    lengths = {}
    for (mod, owner, result), names in groups.items():
        by_owner = lengths.setdefault(len(mod), {}).setdefault(mod, {})
        tests = by_owner.setdefault(owner, [])
        prefix = f'owner=="{owner}"&&' if owner else ""
        room = 120 - len(f"    if {prefix}: return {result}")
        tests.extend((test, result) for test in grouped(names, call_test, room))
    lines = [" match mod.len:"]
    for size, modules in sorted(lengths.items()):
        lines.append(f"  {size}:")
        for mod, by_owner in modules.items():
            branches = []
            for owner, tests in by_owner.items():
                if not owner:
                    branches.extend(f"{test}: return {result}" for test, result in tests)
                    continue
                # Compare the receiver only once for short groups of methods.
                choices_by_name = " elif ".join(f"{test}: {result}" for test, result in tests)
                branch = f'owner=="{owner}": return if {choices_by_name} else: (NO,0)'
                if len(tests) > 1 and len(branch) + len("    if ") <= 120:
                    branches.append(branch)
                else:
                    branches.extend(f'owner=="{owner}"&&{t}: return {r}' for t, r in tests)
            if len(branches) == 1 and len(mod) + len(branches[0]) + len('   if mod==""&&') <= 120:
                lines.append(f'   if mod=="{mod}"&&{branches[0]}')
            else:
                lines.append(f'   if mod=="{mod}":')
                lines.extend(f"    if {branch}" for branch in branches)
    return [*lines, "  _: return (NO,0)", " (NO,0)", ""]


def vector_inputs(module):
    # Only an entire callback input of type const *T borrows a vector item.
    args = next((s.get("type_params") for s in module.get("structs", []) if s["name"] == "Vec"), None)
    if not args or len(args) != 1:
        return []
    methods = {}
    for fn in module.get("fns", []):
        owner, _, name = fn["name"].rpartition(".")
        params = fn.get("params", [])
        if owner != "Vec" or len(params) != 1:
            continue
        inputs, _, tail = params[0]["ty"].partition(")")
        if not inputs.startswith("Fn("):
            continue
        types = inputs[3:].split(", ")
        if all(t == f"const *{args[0]}" for t in types):
            result = tail.strip().partition(" uses ")[0]
            # Leave generic results such as the key of sort_by_key to expression inference.
            scalar = result if result in ("bool", "int") else ""
            methods.setdefault((len(types), scalar), []).append(name)
    return [line for (n, result), names in sorted(methods.items())
            for line in cases("", names, f'({n},"{result}")')]


def qualified_results(modules, declarations):
    # Checked signatures can omit the result's module. Only reuse a qualifier when
    # a single declaration in the entire import graph can supply that type.
    paths = {m["file"]: mod for mod, m in modules.items()}
    providers = {}
    for module in declarations:
        mod = paths.get(module["file"])
        for kind in ("structs", "enums", "ifaces"):
            for record in module.get(kind, []):
                name = record["name"]
                providers[name] = mod if kind == "structs" and name not in providers else None
    for module in declarations:
        mod = paths.get(module["file"])
        if not mod or mod.startswith("_"):
            continue
        results = {}
        for fn in module.get("fns", []):
            method = fn["name"]
            results[method] = fn if method not in results else None
        for fn in modules[mod].get("fns", []):
            decl = results.get(fn["name"])
            if not decl or decl["line"] != fn["line"]:
                continue
            ty = decl.get("ret", "")
            # An uninstantiated generic can retain an unresolved import alias.
            if fn.get("type_params"):
                continue
            if ty.startswith("const *") and fn.get("ret") == ty:
                name = ty.removeprefix("const *")
                if providers.get(name) == mod:
                    yield mod, fn["name"], (mod, name)
                continue
            # A declaration can retain an import alias or already use the short name.
            name = ty.rpartition(".")[2]
            path = providers.get(name)
            if path and path != mod and fn.get("ret") in (ty, name):
                yield mod, fn["name"], (path, name)


def length_fields(modules):
    for mod, module in sorted(modules.items()):
        if mod.startswith("_"):
            continue
        records = [t["name"] for t in module.get("structs", [])
                   if any(f["name"] == "len" and f["ty"] == "uint" for f in t.get("fields", []))]
        if records:
            yield f' if mod=="{mod}"&&owner{choices(records)}: return true'


def sdk_source(modules, declarations):
    by_file = {m["file"]: m for m in declarations}
    owners, records, roles = iterator_shapes(modules)
    calls = {}
    factories = {}
    iterators = []
    maps = {}
    methods = set()
    text_parts = {}
    groups = {}
    slices = []
    sequences = []
    receivers = set()
    for mod in sorted(modules):
        if mod.startswith("_"):
            continue
        functions = sdk_functions(modules, mod, owners, records)
        types = {}
        known = {"str"}
        parents = {}
        for (path, name), shape in owners.items():
            if mod == path:
                known.add(name)
                if role := roles.get((path, name)):
                    maps.setdefault(role, {}).setdefault(mod, []).append(name)
                else:
                    types.setdefault(shape, []).append(name)
        for (count, kind), names in sorted(types.items()):
            iterators.extend(cases(f'mod=="{mod}"&&', names, f"({count},{kind})"))
        # An inferred receiver only needs a name if it provides a method we can project.
        for fn, result in functions:
            owner, _, name = fn["name"].rpartition(".")
            # A guarded string keeps its byte length and byte iteration after unwrapping.
            ret = fn.get("ret", "")
            if ret.startswith(("[]", "const []")):
                sequences.append((mod, owner, name))
                if owner:
                    known.add(owner)
            ret = ret.removeprefix("?")
            if ret.startswith("("):
                parts = tuple_parts(ret)
                mask = sum(1 << i for i, ty in enumerate(parts) if ty == "str")
                if mask:
                    text_parts.setdefault((mod, owner, mask), set()).add(name)
                    if owner:
                        known.add(owner)
            n = result_width(fn) if fn.get("errs") else None
            if n is not None:
                calls.setdefault((mod, owner, n), []).append(name)
                if owner:
                    known.add(owner)
            if owner and result:
                parents.setdefault(result, set()).add(owner)
                if result == "str" or (mod, result) in owners:
                    methods.add(name)
        # Public signatures omit private fields which may require cleanup.
        complete = by_file[modules[mod]["file"]]
        for owner, name, count, kind in reader_options.payloads(complete, functions):
            groups.setdefault((mod, owner, count, kind), []).append(name)
            if owner:
                known.add(owner)
        # A receiver can reach a known method or iterator through several return types.
        pending = list(known)
        while pending:
            for owner in parents.get(pending.pop(), ()):
                if owner not in known:
                    known.add(owner)
                    pending.append(owner)
        # A pointer can select methods without taking on the iteration shape of its target.
        receivers.update((mod, name) for name in known if (mod, name) not in owners)
        for fn, result in functions:
            owner, _, name = fn["name"].rpartition(".")
            if result in known:
                factories.setdefault((mod, owner, result), []).append(name)
                if owner:
                    continue
                params = fn.get("type_params", [])
                if len(params) != 1 or fn["ret"] != f"{result}<{params[0]}>":
                    continue
                inputs = fn.get("params", [])
                if inputs and inputs[0]["ty"] == f"const []{params[0]}" and (mod, result) in owners:
                    _, kind = owners[mod, result]
                    if kind != "0":
                        source = inputs[0]["name"]
                        slices.append(f' if mod=="{mod}"&&name=="{fn["name"]}": return ({kind},"{source}")')
    # Store a scalar on each binding so a receiver can survive name shadowing.
    # All modules share one string result. Record types also need their defining module.
    results = {(m, r) for m, _, r in factories if r != "str"}
    declared = [(m, method, target) for m, method, target in qualified_results(modules, declarations)
                if target[0] != m or target in receivers]
    results.update(target for m, _, target in declared if target[0] == m)
    results.update((m, kind[1:]) for m, _, _, kind in groups if kind.startswith("?"))
    types = {key: i for i, key in enumerate(sorted(results), 2)}
    arms = [f'{i}: ("{m}","{r}")' for (m, r), i in types.items()]
    results = [f"  {arm}," for arm in arms]
    factories = {(m, owner, 1 if r == "str" else types[m, r]): names
                 for (m, owner, r), names in factories.items()}
    for mod, owner, name in sequences:
        factories.setdefault((mod, owner, "NO-1"), []).append(name)
    claimed = {(m, o, n) for (m, o, _), names in factories.items() for n in names}
    for mod, method, target in declared:
        owner, _, name = method.rpartition(".")
        if target in types and (mod, owner, name) not in claimed:
            factories.setdefault((mod, owner, types[target]), []).append(name)
    fields = [line for (mod, owner, mask), names in sorted(text_parts.items())
              for line in cases(f'mod=="{mod}"&&owner=="{owner}"&&', names, mask)]
    map_roles = [line for role, paths in sorted(maps.items()) for mod, names in paths.items()
                 for line in cases(f'mod=="{mod}"&&', names, role)]
    lookup = ["/// Generated from public SDK signatures by bench/test_vscode_reader.py --print-calls.",
              "import ast: NO", "",
              "pkg has_name(name,items str) bool:",
              " start=0",
              " for i..items.len:",
              "  if items[i]!=' ': continue",
              "  if i-start==name.len&&items[start..i]==name: return true",
              "  start=i+1",
              " items[start..]==name",
              "",
              "pkg function(mod,name str) (uint,uint):", *dispatch(calls, factories, methods=False)]
    lines = ["/// Generated from public SDK signatures by bench/test_vscode_reader.py --print-sdk.",
             "import ast: NO", "import view_sdk_calls: function,has_name", "",
             "_lookup(mod,owner,name str) (uint,uint):", ' if owner=="": return function(mod,name)',
             *dispatch(calls, factories, methods=True),
             "pkg width(mod,owner,name str) uint:", " n,_=_lookup(mod,owner,name)", " n", "",
             "pkg receiver(key uint) (str,str):", " match key {", *results, '  _: ("","")', " }", "",
             'pkg factory(mod,name str,owner str="") uint:', " _,key=_lookup(mod,owner,name)", " key", "",
             "pkg length_field(mod,owner str) bool:", *length_fields(modules), " false", "",
             "pkg const TEXT=1", "pkg const SEQUENCE=NO-1",
             "pkg iterable_method(name str) bool:", *cases("", methods, "true"), " false",
             "", "pkg text_fields(mod,owner,name str) uint:", *fields, " 0",
             "", "pkg vector_callback(name str) (uint,str):", *vector_inputs(modules.get("vec", {})), ' (0,"")',
             "", "pkg const VALUE=1", "pkg const REF=2", "pkg const SLICE=3", "",
             "pkg slice_item(mod,name str) (byte,str):", *sorted(slices), ' (0,"")', "",
             "pkg map_role(mod,name str,container,cursor,drain uint) ?uint:", *map_roles, " none", "",
             "pkg item(mod,name str) (uint,byte):", *iterators, " (0,0)", ""]
    tests = [line for (m, o, n, kind), names in sorted(groups.items())
             for line in cases(f'mod=="{m}"&&owner=="{o}"&&argc=={n}&&', names, reader_options.code(m, kind, types))]
    guards = ["/// Generated from public SDK signatures by bench/test_vscode_reader.py --print-options.",
              "pkg const SCALAR=1", "pkg const TEXT=2", "pkg const RECEIVER_BASE=4", "",
              "pkg payload(mod,owner,name str,argc uint) byte:", *tests, " 0", ""]
    return {
        "sdk": ("view_sdk", "\n".join(lines)),
        "calls": ("view_sdk_calls", "\n".join(lookup)),
        "options": ("view_sdk_option", "\n".join(guards)),
    }


def choices(names):
    return ("==" if len(names) == 1 else " in ") + ",".join(json.dumps(name) for name in sorted(names))


def reader_sdk(qq, work, settings):
    source = work / "sdk.qq"
    names = sorted(p.stem for p in (ROOT / "std").glob("*.qq")
                   if not p.name.startswith("_") and not p.stem.endswith("_test"))
    source.write_text("".join(f"import std/{mod}\n" for mod in names), encoding="utf-8")
    sigs = subprocess.check_output([qq, "sigs", "--pub", "--json", "--lines", source],
                                   cwd=work, env=settings, timeout=60)
    root = (ROOT / "std").resolve()
    modules = {Path(m["file"]).resolve(): m for m in json.loads(sigs)["modules"]}
    sdk = {path.stem: m for path, m in modules.items() if path.parent == root}
    missing = set(names) - sdk.keys()
    if missing:
        raise RuntimeError(f"Missing SDK signatures for {sorted(missing)}")
    # Both calls use absolute paths. Pass the checked compiler's exact file spellings.
    files = [m["file"] for path, m in modules.items() if path != source]
    syntax = subprocess.check_output([qq, "sigs", "--no-deps", "--json", "--lines", *files],
                                     cwd=work, env=settings, timeout=60)
    declarations = json.loads(syntax)["modules"]
    if {m["file"] for m in declarations} != set(files):
        raise RuntimeError("Incomplete SDK declaration list")
    return sdk_source(sdk, declarations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--node", default="node")
    outputs = parser.add_mutually_exclusive_group()
    for flag in ("sdk", "calls", "options"):
        outputs.add_argument(f"--print-{flag}", dest="output", action="store_const", const=flag,
                             help=f"write the offline reader {flag} signatures to stdout")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-vscode-reader-") as tmp:
        work = Path(tmp).resolve()
        out_dir = work / "reader"
        settings = dict(
            os.environ,
            QQ_STD=str(ROOT / "std"),
            QQ_CACHE_DIR=str(work / "cache"),
        )
        generated = reader_sdk(args.qq.resolve(), work, settings)
        if args.output:
            print(generated[args.output][1], end="")
            return
        for flag, (name, content) in generated.items():
            path = ROOT / f"selfhost/src/{name}.qq"
            if path.read_text(encoding="utf-8") != content:
                raise RuntimeError(f"Refresh {path.name} with bench/test_vscode_reader.py --print-{flag}")
        subprocess.run(
            [args.qq.resolve(), "build", "-t", "web", "-o", out_dir, ROOT / "selfhost/src/view.qq"],
            cwd=work,
            env=settings,
            check=True,
            timeout=90,
        )
        wasm = out_dir / "app.wasm"
        if not wasm.is_file():
            raise RuntimeError(f"missing reader wasm output at {wasm}")
        subprocess.run(
            [args.node, "-e", RUNNER, wasm],
            cwd=ROOT / "editors/vscode",
            check=True,
            timeout=60,
        )
    print("VS Code reader suite passed")


if __name__ == "__main__":
    main()
