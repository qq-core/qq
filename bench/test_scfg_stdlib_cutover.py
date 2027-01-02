#!/usr/bin/env python3
"""Check standard library entry points, flagship imports and ownership transfers in cutover mode."""
from argparse import ArgumentParser
from pathlib import Path
import tempfile

from test_scfg_apps_cutover import ROOT, arguments, check_apps, check_pair

REQUIRED_CLEAN = {
    "_http_head", "_mock_hooks", "_sync_pool_lifecycle_test", "_tls_trust", "bufio", "channel", "collections", "cookies",
    "csv", "h2", "h2_hdr", "http", "http_frame", "http_host", "http_tls", "http_wire", "kv", "mock", "multipart",
    "owned_map", "owned_set", "par", "serde", "tls_io", "tls_net", "toml", "toml_scalar", "url", "ws", "ws_io",
    "ws_session", "ws_wire",
}
DECLARATIONS_ONLY = {"_sdk", "webaudio_abi", "webgl_abi", "webgl_const"}


# Generic-only sources have no entry bodies until a caller instantiates them.
GENERIC_CALLERS = {
    "_map_storage": (
        """import std/map
populate() uses alloc:
 use names=map.str_with_cap_fast(4)
 names.set("key",5)
 use ids=map.u64_with_cap_fast(4)
 ids.set(3,7)
 use counts=map.with_cap_fast<word,uint>(4)
 p=counts.get_or_put(3,11)
 *p+=1
""",
    ),
    "_par_try": (
        """import std/par
work(n uint) uint!err(uint):
 if n==0: fail err(n)
 n*2
collect(n uint) uint!thread uses alloc sync:
 f=par.go_try(work,n)?
 f.join() catch {err(e): return e}
""",
    ),
    "_serde_update": (
        """import std/serde
struct Row: id uint,enabled bool
read(src str) uses alloc:
 rows Row[2]
 serde.from_json_into(src,&rows) !_ {return}
""",
    ),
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
    required = REQUIRED_CLEAN | {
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
    pending = {}
    for name, path in selected:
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


LINUX_SYNC_CALLER = """import linux_sync
import std/vec

struct SyncEmitter: hits uint
SyncEmitter.base() uint: 4
SyncEmitter.timeout() uint: 16
SyncEmitter.create(pos uint) uint: pos+10
SyncEmitter.lock() uint:
 hits|=1
 50
SyncEmitter.unlock() uint:
 hits|=2
 51
SyncEmitter.wait(lock,unlock uint) uint: lock+unlock
SyncEmitter.wait_timeout(lock,unlock,trap_pos uint) uint: lock+unlock+trap_pos
SyncEmitter.wake(count uint) uint: count+100

test "concrete Linux sync emitter":
 use positions=vec.zeros<uint>(17)
 emitter=SyncEmitter{}
 _=positions.len
 _=emitter.hits
"""


def check_linux_sync(binaries, sdk, module):
    # The caller shares the package with the emitter. Only the emitter call changes between checks.
    with tempfile.NamedTemporaryFile(prefix="qq_scfg_linux_sync_", suffix=".qq", dir=module.parent, delete=False) as f:
        caller = Path(f.name)
    try:
        caller.write_text(LINUX_SYNC_CALLER, encoding="utf-8")
        _, instances = check_pair(binaries, caller, sdk, {})
        # The sync emitter can be checked before and after its slot mask change.
        if any(line.startswith("pkg struct Slots:") for line in module.read_text(encoding="utf-8").splitlines()):
            call = (
                " slots=linux_sync.Slots{4,5,6,7,8,9,10,11,12,16}\n"
                " linux_sync.emit(&emitter,1<<10,&positions,0,0,43,true,&slots)\n"
            )
        else:
            call = " linux_sync.emit(&emitter,(1<<6)|linux_sync.TIMED,&positions,0,0,43)\n"
        caller.write_text(LINUX_SYNC_CALLER + call, encoding="utf-8")
        check_pair(binaries, caller, sdk, {}, caller_of=(module, instances))
    finally:
        caller.unlink()


def check_imports(binaries, sdk, part="all"):
    # The standalone C11 emitter and the main compiler each need a full graph check.
    if part in ("all", "compiler", "c11"):
        mir_dir = ROOT / "selfhost/mir"
        c11 = tuple(mir_dir / f"mir_{name}.qq" for name in ("c11", "c11_scan", "scan"))
        check_pair(binaries, c11[0], sdk, {}, imports_only=True, clean_bodies=c11)
        print(f"Standalone C11 cutover passed for {len(c11)} sources")
    if part in ("all", "compiler", "main"):
        check_compiler_imports(binaries, sdk)
    if part in ("all", "mir"):
        check_mir_sources(binaries, sdk)


def check_compiler_imports(binaries, sdk):
    source = ROOT / "selfhost/src"
    groups = {
        "scfg": (
            "alias_proof", "alias_slot", "alias_write", "assign", "byte_sink",
            "call_effect", "call_loans", "call_store", "call_util",
            "capture", "captured_close", "checked_copy", "close_effects", "close_table", "drop_effects",
            "drop_fields", "drop_mut", "element_address", "format", "frame",
            "diag_timeline", "global", "inputs", "ir", "liveness", "lower", "lower_binding", "lower_call", "lower_loop",
            "lower_place", "lower_util", "ops", "optional_address", "partial",
            "proj", "projection_cleanup", "ptr_copy", "ptr_index", "reach", "read", "rel", "replacement",
            "reservation", "reserved", "row", "send_diagnostic", "slot_load", "slots", "smoke", "solve",
            "stable_records", "state", "storage", "store_order", "string_fields", "sum_open", "sum_replace",
            "sum_stability", "sum_storage", "sum_util", "table", "table_path", "table_value", "temp_receiver",
            "temps",
            "call_field_address", "call_lock",
        ),
        "doc": (
            "builtin", "comments", "exports", "expr", "fence", "html", "members", "receiver", "test_source",
        ),
        "mir": (
            "bridge", "bridge_calls", "bridge_fields", "bridge_layout", "bridge_tail",
            "x64_emit", "x64_pack", "x64_transfer",
        ),
        "bk": ("arith_pair", "ret_place", "rotate", "scan", "util"),
        "cli": (
            "atomic", "bench", "check_report", "child_signal_emit", "coverage_flags", "coverage_lcov", "dap",
            "doc_test", "doctor", "find_term", "fmt", "profile", "sdk_hint", "test_cases",
            "test_output", "test_paths", "update", "verify", "view",
        ),
        "lsp": ("actions", "analysis", "builtins", "lookup", "symbols", "sync", "uri", "wire"),
        "interp": ("float", "mt_ctx", "mt_wait", "races", "shadow", "word"),
        "pkg": (
            "audit_rows", "cache_paths", "fetch", "lock", "mvs", "mvs_peers", "paths", "publish", "semver",
            "source", "spec", "unpack", "vendor",
        ),
        "prof": ("a64", "capture", "collect", "elf", "events", "native", "x64"),
        "cgen": (
            "accept_flags", "capture", "child_signal", "clock_ns", "cond", "crc32", "fd_result", "file_seek",
            "file_stat", "fs_at", "fs_lock_range", "isa", "launch", "mkdir", "poll", "proc", "random", "reactor",
            "release_traps", "rename", "self", "set_nb", "sha256", "signal", "signal_runtime", "tcp_connect",
            "tcp_listen", "tcp_port", "tcp_socket", "thread", "udp", "wait_ms", "win_path", "winsock",
            "winsock_header",
        ),
        "verify": (
            "contract", "elf_dyn", "elf_versions", "exec", "fields", "inv", "ip", "ip_graph", "macho_dyn",
            "mc_a64", "mc_rv32",
            "mc_rv64", "mc_rv64_call", "mc_rv64_state", "mc_wasm", "mc_x64", "pe_iat", "refine", "rel", "report",
            "rv32_replay", "scan", "smt", "x64_decode", "x64_index", "x64_loops", "x64_return", "x64_scalar", "x64_state",
        ),
        "a64": (
            "asm", "atomic", "byte", "cfi", "checked_read", "crc", "div", "div_pair", "ext_call", "f32", "fp_peep",
            "fs_at", "ind_call", "intrinsic", "licm_addr", "linux", "linux_alloc", "linux_args", "linux_callback",
            "linux_cap", "linux_fs", "linux_net", "linux_proc", "linux_pthread", "linux_reactor", "linux_signal",
            "linux_sync", "linux_udp",
            "lock_range", "long_eq", "macho", "macos_accept", "macos_reactor", "macos_signal", "macos_udp",
            "map", "map_fields", "move", "neon", "opt10", "opt10_licm",
            "opt12", "opt12_emit", "opt14", "opt6", "opt6_p1", "opt6_p1_aux", "opt6_p1_mem", "opt7", "opt9",
            "opt9_cfg", "opt9_sub", "poll", "readonly", "reg", "rt", "rt_cap", "rt_ext", "rt_proc", "scalar",
            "sha2", "sw", "sw_cold",
        ),
        "rv": (
            "bits", "branch", "const_clear", "inline_copy", "int", "lvn", "peep", "slice", "stlf", "unpack",
        ),
        "rv32": ("asm", "gen"),
        "rv64": (
            "args", "asm", "bt", "call_line", "cap", "fd", "fs_at", "linux_sync", "lock_range", "net", "proc",
            "reactor", "relax", "ret_copy", "rt", "sha2", "signal", "udp",
        ),
        "wasm": (
            "abi", "bind", "cond", "enc", "entry", "f32", "fold", "iface", "isa", "loop", "modopt", "node",
            "opt", "outline", "peep", "scalar", "trace", "wasi", "wasi_io", "web",
            "web_events", "web_features", "web_gl", "web_gpu", "web_media", "web_worker",
            "webaudio", "webgl",
        ),
        "drop": ("compare", "emit", "fresh", "global_projection", "must", "snapshot"),
        "err": ("runtime", "syntax"),
        "record": ("loop", "storage"),
        "safety": (
            "advance", "alias_loc", "alias_name", "alias_report", "assign", "capture", "close", "cursor", "cursor_read",
            "field_return", "flags", "global_locals", "intra", "intra_collect", "intra_sum", "place_flow", "rebind",
            "retaining", "rows", "split", "split_pairs",
        ),
        "view": (
            "array", "bin_rows", "call_rows", "fn_result", "layout", "length", "member",
            "sites", "specialize", "type_scope",
        ),
        "x64": (
            "arith_pair", "asm", "bounds", "bt", "cfi", "compact", "copy_loop", "count", "crc", "ext_call", "ext_norm",
            "fp_vec", "frame_alu", "fs_at", "icf", "inl_result", "lea", "linux_alloc", "linux_cap", "linux_fs",
            "linux_link", "linux_net", "linux_proc", "linux_reactor", "linux_signal", "linux_udp", "lit_iter",
            "lock_range", "mul_add", "narrow_div", "narrow_logic", "opt2", "opt4", "ret_copy", "rev_scan", "rmw",
            "rt_linux", "rt_sys", "rt_win", "scalar",
            "scalar_rhs", "sha2", "simd", "simd_enc", "stack_idx", "tco", "trap", "vec", "win_args", "win_cap",
            "win_fs", "win_net", "win_path", "win_proc", "win_signal", "win_udp",
        ),
    }
    clean = tuple(source / f"{prefix}_{name}.qq" for prefix, names in groups.items() for name in names)
    frontend = (
        "diag_branch", "diag_ownership", "diag_take_sdk", "diag_timeline",
        "ast", "ast_control", "builtin_names", "call_graph", "check_cache", "closure_init", "diag_buffer",
        "diag_catch_group", "diag_edit", "diag_hints", "doc_send_sync", "eff_blame_label",
        "fn_pointer_hint", "fstr_effects", "intrinsic", "iter_view", "lex_source",
        "local_use",
        "match_diag", "mono_closure", "mono_name", "optional_branch", "pcond", "peer_field_types", "peffects",
        "phead", "plet", "prs",
        "receiver_field_diag", "return_flow", "scope_index", "sigs_effects", "sigs_qual", "sigs_reexports", "tok",
        "typed", "validate_facts",
    )
    clean += tuple(source / f"{name}.qq" for name in frontend)
    mir = (
        "alloc", "bce", "bce_prefix", "coalesce", "combine", "constants", "diagnostics", "entry",
        "flow", "forward", "gvn", "inline", "ir", "licm", "loans", "locations", "lower", "lower_state",
        "lower_unsigned", "membership", "native", "opt", "option", "owner", "replay", "rotate",
        "sequence", "source", "wasm", "wasm_cost", "wasm_pack", "wasm_pack_final", "x64",
    )
    clean += tuple(source.parent / "mir" / f"mir_{name}.qq" for name in mir)
    tooling = (
        "lsp",
        "autofix", "cli_refactor", "cov_emit", "dap_dwarf", "dap_entry", "dap_io", "dap_launch",
        "dap_slots", "dap_test", "dap_values", "explain", "find_rows", "help", "help_commands", "init",
        "load_dirs", "lsp_rename_graph",
        "mod_cache",
        "mod_cache_c_build", "mod_cache_c_partition", "mod_cache_c_tool", "mod_cache_codec", "mod_cache_edit",
        "mod_cache_io", "mod_cache_schema",
        "mod_cache_native_x64", "mod_cache_verify_body", "reexport", "refs_args", "refs_callees", "sqlite_imports",
        "test_hooks",
    )
    support = (
        "verify_sites",
        "agg_eq", "bk_fp_loop", "bk_tco", "byte_count", "byte_lane", "c_chunk_order", "c_hdr_guard", "c_hdr_slice",
        "c_link", "cgen_line_rows", "cgen_open_fd", "cgen_stdio", "clock_rt", "debug_elf", "direct_float",
        "dwarf_line", "eh_frame", "elf64", "elf_dso", "elf_verwrite", "ffi_ty",
        "f32_loop", "help_pages", "infer_lambda_recovery", "linux_abi", "linux_ipv6", "linux_ipv6_asm",
        "linux_pthread", "linux_slab", "linux_sync", "macho_dyn",
        "macho_symbols", "magic", "mir_bridge_traps", "numeric_bounds", "pe", "pe_crt_exports", "pe_exports",
        "reg_alloc",
        "rv_frame", "rv_packed_opt", "rv_rhs", "safety_backing", "safety_stack", "trap_table", "verify_x64_cmp",
        "word_icf",
    )
    clean += tuple(source / f"{name}.qq" for name in tooling + support)
    count, _ = check_pair(
        binaries, source / "main.qq", sdk, {}, imports_only=True, clean_bodies=clean,
        generic_checks={source / "linux_sync.qq": check_linux_sync},
    )
    print(f"Selfhost imports and {len(clean)} compiler modules have {count} remaining diagnostics")


def check_mir_sources(binaries, sdk):
    # Standalone MIR sources and tests need their own entry points.
    mir_sources = sorted((ROOT / "selfhost/mir2").rglob("*.qq"))
    if not mir_sources:
        raise AssertionError("standalone MIR sources are missing")
    for path in mir_sources:
        check_pair(binaries, path, sdk, {}, require_body=path.name.endswith("_test.qq"))
    print(f"Standalone MIR cutover passed for {len(mir_sources)} sources")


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
    group.add_argument("--imports-only", nargs="?", const="all", choices=("all", "compiler", "main", "c11", "mir"))
    group.add_argument("--callers-only", action="store_true")
    binaries, sdk, args = arguments(parser)
    if args.sdk_part:
        part, total = args.sdk_part
        if not 1 <= part <= total:
            parser.error("expected 1 <= PART <= TOTAL")
        check_modules(binaries, sdk, part, total)
    elif args.imports_only:
        check_imports(binaries, sdk, args.imports_only)
    elif args.callers_only:
        check_callers(binaries, sdk)
    else:
        check_modules(binaries, sdk, 1, 1)
        check_imports(binaries, sdk)
        check_apps(binaries, sdk)
        check_callers(binaries, sdk)


if __name__ == "__main__":
    main()
