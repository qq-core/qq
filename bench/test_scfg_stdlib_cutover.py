#!/usr/bin/env python3
"""Check standard library entry points, flagship imports and ownership transfers in cutover mode."""
from argparse import ArgumentParser
from pathlib import Path
import tempfile

from test_scfg_apps_cutover import (
    BUFIO, CSV, FS, HTTP, ROOT, SERDE, TOML, URL, VEC,
    arguments, check_apps, check_pair,
)

MOCK = {
    **FS, "_mock_hooks": {"E122": 3}, "mock": {"E122": 1},
    "owned_map": {"E122": 3}, "vec": {"E130": 4},
}
MAIN_IMPORTS = {**HTTP, **TOML, "cell": {"E130": 1}, "vec": {"E130": 5}}
# A standalone source can also check instantiated functions in its imports.
PENDING = {
    **dict.fromkeys((
        "_http_head", "cookies", "h2", "h2_hdr", "http", "http_frame", "http_host", "http_wire", "ws", "ws_wire",
    ), HTTP),
    "ws_session": FS,
    **dict.fromkeys(("_sync_pool_wait_test", "channel", "context", "par"), {"par": {"E122": 1}}),
    **dict.fromkeys(("_mock_hooks", "mock"), MOCK),
    **dict.fromkeys(("owned_map", "owned_set"), VEC),
    **dict.fromkeys(("toml", "toml_scalar"), TOML),
    "_tls_trust": FS,
    "bufio": BUFIO,
    "collections": {"collections": {"E130": 5}, "vec": {"E130": 2}},
    "csv": CSV,
    "http_tls": {**HTTP, **VEC},
    "kv": {"kv": {"E122": 1}},
    "multipart": HTTP,
    "serde": SERDE,
    **dict.fromkeys(("tls_io", "tls_net", "ws_io"), FS),
    "url": URL,
}
DECLARATIONS_ONLY = {"_sdk", "webaudio_abi", "webgl_abi", "webgl_const"}


# Generic-only sources have no entry bodies until a caller instantiates them.
GENERIC_CALLERS = {
    "opt": (
        """import std/opt
write() uses panic:
 n ?uint=1
 p=opt.as_mut(&n) else trap()
 *p=2
""",
        """import std/opt
read() uses panic:
 n ?uint=2
 q=opt.as_ref(&n) else trap()
 assert(*q==2)
""",
    ),
    "serde_view": (
        """import std/json_view
import std/serde_view as sv
read(field json_view.Field) uses alloc:
 _=sv.decode<uint>(field) !_ {return}
 _=sv.optional<uint>(field) !_ {return}
 n uint=0
 sv.patch(field,&n) !_ {return}
""",
    ),
    "serde_map": (
        """import std/serde_map
import std/owned_map
read(src str) uses alloc:
 _=serde_map.from_json_exact<owned_map.OwnedStrMap<uint>>(src) !_ {return}
""",
        """import std/serde_map
import std/owned_map
write(m const *owned_map.OwnedStrMap<uint>) uint uses alloc:
 out=serde_map.to_json_buf(m)
 out.len
""",
    ),
}


def check_modules(binaries, sdk, part, total):
    paths = sorted(sdk.rglob("*.qq"))
    names = {p.relative_to(sdk).with_suffix("").as_posix(): p for p in paths}
    required = set(PENDING) | {
        "_gzip_dynamic", "_gzip_verify", "cell", "context", "fs", "fs_ops", "fs_walk", "glob", "gzip",
        "gzip_enc", "map", "metal", "png", "regex", "str", "uuid", "vec", "window", "window_macos", "zip",
    }
    for name, test in (("opt", "opt_owner"), ("serde_map", "serde_owned_map"), ("serde_view", "json_view_serde")):
        if (ROOT / "tests/qq" / f"{test}.qq").is_file():
            required.add(name)
    if missing := required - names.keys():
        raise AssertionError(("missing standard library sources", sorted(missing)))
    selected = list(names.items())[part - 1::total]
    if not selected:
        raise AssertionError(("empty standard library group", part, total))
    clean = 0
    for name, path in selected:
        pending = PENDING.get("owned_map" if name == "serde_map" else name, {})
        body = name not in DECLARATIONS_ONLY and name not in GENERIC_CALLERS
        count, instances = check_pair(binaries, path, sdk, pending, require_body=body)
        for source in GENERIC_CALLERS.get(name, ()):
            with tempfile.TemporaryDirectory(prefix="qq_scfg_generic_") as tmp:
                caller = Path(tmp) / f"{name}-caller.qq"
                caller.write_text(source)
                extra, _ = check_pair(binaries, caller, sdk, pending, caller_of=(path, instances))
                count += extra
        clean += count == 0
    print(f"Group {part}/{total} accepted {clean}/{len(selected)} standard library roots on both stages")


def check_imports(binaries, sdk):
    count, _ = check_pair(binaries, ROOT / "selfhost/src/main.qq", sdk, MAIN_IMPORTS, imports_only=True)
    print(f"Selfhost imports have {count} remaining diagnostics")


REUSE = '''import std/str
f() bool uses alloc:
 b=str.buf_from("buffer")
 moved=b.take()
 assert(b.len==0&&b.cap==0)
 b.push("reused")
 b.as_str()=="reused"&&moved.as_str()=="buffer"
'''
STALE = '''import std/str
f() byte uses alloc:
 b=str.buf_from("buffer")
 view=b.as_str()
 moved=b.take()
 _=moved.len
 view[0]
'''
POINTER = '''import std/str
detach(b *str.Buf) str.Buf: b.take()
reuse(b *str.Buf) uses alloc:
 moved=detach(b)
 b.push(moved.as_str())
check(b *str.Buf) byte uses alloc:
 moved=b.take()
 view=moved.as_str()
 b.push("other")
 _=view.len
 moved.push("x")
 view[0]
'''
OWNED_RETURN = '''import std/vec
struct Walk: out vec.Vec<byte>, counts *uint
get() vec.Vec<byte> uses alloc:
 n uint=0
 w=Walk{out=vec.zeros<byte>(1),counts=&n}
 *w.counts=1
 w.out[0]=1
 w.out.take()
main() uses alloc:
 v=get()
 assert(v[0]==1)
'''


def check_callers(binaries, sdk):
    with tempfile.TemporaryDirectory(prefix="qq_scfg_stdlib_") as tmp:
        for name, source, stale in (
            ("reuse", REUSE, False), ("stale", STALE, True),
            ("pointer", POINTER, True), ("owned-return", OWNED_RETURN, False),
        ):
            path = Path(tmp) / f"{name}.qq"
            path.write_text(source)
            expected = [("E130", len(source.splitlines()), 2)] if stale else []
            check_pair(binaries, path, sdk, {}, expected=expected)
        print("Both stages passed all ownership transfer checks")


def main():
    parser = ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--sdk-part", nargs=2, type=int, metavar=("PART", "TOTAL"))
    group.add_argument("--imports-only", action="store_true")
    group.add_argument("--callers-only", action="store_true")
    binaries, sdk, args = arguments(parser)
    if args.sdk_part:
        part, total = args.sdk_part
        if not 1 <= part <= total:
            parser.error("expected 1 <= PART <= TOTAL")
        check_modules(binaries, sdk, part, total)
    elif args.imports_only:
        check_imports(binaries, sdk)
    elif args.callers_only:
        check_callers(binaries, sdk)
    else:
        check_modules(binaries, sdk, 1, 1)
        check_imports(binaries, sdk)
        check_apps(binaries, sdk)
        check_callers(binaries, sdk)


if __name__ == "__main__":
    main()
