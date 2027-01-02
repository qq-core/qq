# `qq` Stability & Machine-Interface Contract

This document defines the stability tiers, machine-readable JSON schemas, persistent query protocol, exit codes, diagnostic code registry, keyword rules, reproducibility guarantees, and evolution policy for `qq v0.7.2+`. Pin `bin/qq` (or Stage 0 `qqc`) and `std/` to the exact same repository revision. Check the active compiler version with `qq --version`.

## Stability Tiers

| Tier | Meaning | Change Policy |
| --- | --- | --- |
| `Stable v0.7+` | Machine interfaces and core guarantees relied on by coding agents, CI harnesses, and editors across `0.7.x` and subsequent `0.x` releases. | Changes within each `0.x` minor line must be additive. Breaking changes require a minor version bump (`0.x+1.0`), a migration note, and updated protocol tests in `bench/`. |
| `Evolving` | Functional interfaces whose core shape works today but may gain new variants, flags, or refinements before `1.0`. | These interfaces may change between minor `0.x` releases with changelog notes. Consumers should ignore unknown fields and match on documented keys only. |
| `Experimental` | Early-stage features, backend-specific options, or human-facing text formatting not yet frozen as a wire contract. | Subject to change in any pre-1.0 release without deprecation windows. |

### Surface Classification Matrix

| Surface | Tier | Verification Harness |
| --- | --- | --- |
| CLI exit-code contract (`0`, `1`, `2` + `E001`) | `Stable v0.7+` | `bench/fix_edits.py`, `bench/safety_report.py` |
| CLI presets (`c`, `t`, `d`, `s`, `m`, `x`, `v`) | `Stable v0.7+` | `bench/repro_check.py` |
| `qq c --json` / `qqc check --json` & `--fix --dry-run --json` edit contract | `Stable v0.7+` | `bench/fix_edits.py`, `bench/repro_check.py` |
| `qq safety --json`, `qq cost --json`, `qq impact --json` | `Stable v0.7+` | `bench/safety_report.py`, `bench/query_session.py` |
| `qq safety --tests --json` and the optional `native_link` field | `Evolving` | `bench/test_pkg_link.py` |
| `qq ownership NAME [--full] --json` and `ownership NAME [--full]` in `qq serve` | `Evolving` | `bench/query_session.py` |
| `qq find --json` and `find TERMS...` in `qq serve` | `Evolving` | `bench/find.py`, `bench/cli_resources.py` |
| `qq sigs --json`, `qq map --json`, `qq verify --json`, `qq test --json` | `Stable v0.7+` | `bench/query_session.py`, `bench/repro_check.py` |
| `qq verify --root-only [--json]` report scope | `Evolving` | `bench/test_verify_root_report.py` |
| `qq verify --snapshot` and `qq verify --baseline FILE` | `Evolving` | `bench/test_verify_snapshot.py` |
| `qq bench --json` timing fields and `"p95_method":"nearest_rank"` | `Evolving` | `bench/test_cli_bench.py` |
| Root-scoped `qq lint [--fix] [--json]` diagnostics `E131`, `L001` to `L003` and whitespace repair | `Evolving` | `bench/test_cli_lint.py` |
| `qq doctor --json` host-tool status and feature report | `Evolving` | `bench/test_doctor.py` |
| SDK module names such as `qq doc par`, compact listings with `--compact` or `--all` and batch `qq doc [--compact] std/<mod>.<symbol> ...` | `Evolving` | `bench/test_doc_compact_symbols.py`, `bench/test_introspection.py` |
| `qq api-check --snapshot` and `qq api-check --baseline FILE` for public declarations and selected ownership facts | `Evolving` | `bench/test_api_check.py` |
| `qq refactor ... --json` checked edit preview and write result | `Evolving` | `bench/cli_resources.py`, `bench/lsp_session.py` |
| `qq serve` line-delimited JSON protocol (`c`, `s`, `x`, `safety`, `cost`, `refs`, `impact`) | `Stable v0.7+` | `bench/query_session.py`, `bench/safety_report.py` |
| Diagnostic code permanence (`E001..E020`, `E100..E136`) | `Stable v0.7+` | `bench/safety_matrix.py`, `bench/fix_edits.py`, `bench/test_dx_private_fields.py` |
| Reserved vs contextual keyword split & core language semantics | `Stable v0.7+` | `cargo test`, `bench/safety_matrix.py` |
| Reproducible build guarantees | `Stable v0.7+` | `bench/repro_check.py --strict` |
| `qq init`, `qq add`, `qq sync`, `qq list`, `qq info` and `qq pkg-verify --json` with dependency capability policy | `Evolving` | `bench/cli_resources.py`, `bench/test_pkg_unsafe_policy.py` |
| `[workspace]` and `[link]` manifest sections | `Evolving` | `bench/test_pkg_workspace.py`, `bench/test_pkg_link.py` |
| `qq test --workspace` root and member test discovery | `Evolving` | `bench/test_pkg_workspace.py` |
| `qq update --json`, `qq update --check --json` | `Evolving` | `bench/test_install.py` |
| `qqc check --jsonl` legacy stream & compiler-specific diagnostic `fix`/`level` fields | `Evolving` | `bench/fix_edits.py` |
| `qq lsp`, module and single-symbol `qq doc`, `qq audit --json`, `qq sym --json`, human text layouts | `Evolving` | `bench/lsp_session.py`, `bench/test_doc_html.py`, `bench/repro_check.py` |
| Incremental LSP document sync, inlay hints, and workspace symbols | `Evolving` | `bench/test_lsp_incremental.py`, `bench/lsp_session.py` |
| Implicit cleanup effect checking | `Evolving` | `bench/safety_matrix.py -k effect_nested_cleanup -k array_projection_close_effect` |
| `-g` / `--debug` output and trap frames | `Evolving` | `bench/test_debuginfo.py`, `bench/test_a64_traps.py`, `bench/test_c11_traps.py` |
| `x86_64-windows` execution, `aarch64-raw`/`x86_64-raw`, SMT `.smt2` export format | `Experimental` | `bench/x64_runtime.py`, `bench/validate_bins.py` |

## Standard Library Module Status

Each public module in `std/` has an API stability tier. The tier is independent of audit coverage. Files whose names start with `_` and files with no public declarations are internal.

| Tier | Modules | Verification baseline |
| --- | --- | --- |
| `Stable v0.7+` | `bytes`, `cell`, `errors`, `io`, `iter`, `map`, `mem`, `os`, `path`, `str`, `str_float`, `vec` | Cross-backend strict-borrow tests and the core `std` checks |
| `Evolving` | `async`, `box`, `channel`, `collections`, `context`, `map_iter`, `opt`, `owned_map`, `owned_set`, `par`, `sort`, `sync`, `sync_pool` | Ownership checks, [optional payload borrows](tests/qq/opt_owner.qq), [shared-channel coverage](tests/qq/shared_chan.qq) and [threaded stress tests](bench/torture_tsan.py) |
| `Evolving` | `bufio`, `bufio_tcp`, `cli`, `fs`, `fs_walk`, `glob`, `kv`, `mock`, `net`, `signal`, `time` | I/O limits, [signal handling](bench/test_signal.py), [filesystem traversal](bench/test_fs_traversal.py) and [recovery tests](bench/test_kv_recovery.py) |
| `Evolving` | `net_udp` | [Packet boundaries, truncation, cancellation and multicast](tests/qq/net_udp.qq) |
| `Evolving` | `aead`, `crypto`, `decimal`, `ed25519`, `pq`, `rand`, `sha3`, `sha512`, `uuid`, `x25519` | Test vectors, input bounds and error handling |
| `Evolving` | `csv`, `encoding`, `gzip`, `gzip_enc`, `html`, `json`, `json_builder`, `json_ext`, `json_pull`, `json_view`, `png`, `regex`, `regex_ext`, `regex_lines`, `serde`, `serde_map`, `serde_view`, `tar`, `template`, `toml`, `unicode`, `xml`, `xml_decl`, `yaml`, `zip` | Resource limits, malformed inputs, [streaming gzip checks](bench/apps/gzip/test_cli.py) and [bounded parser fuzzing](bench/fuzz_tier3_parsers.py) |
| `Evolving` | `deflate` | [Incremental zlib and raw DEFLATE checks](tests/qq/deflate.qq) |
| `Evolving` | `ws_session` | [WebSocket frame and close handling](tests/qq/ws_session.qq) |
| `Evolving` | `tls_io` | [Nonblocking TLS records and shutdown checks](tests/qq/tls_io.qq) |
| `Evolving` | `ws_io` | [TCP](tests/qq/ws_session_tcp.qq) and [TLS](tests/qq/ws_session_poll_tls.qq) WebSocket transport checks |
| `Evolving` | `cookies`, `dns`, `dns_name`, `h2`, `hpack`, `http`, `http_frame`, `http_tls`, `http_wire`, `multipart`, `tls`, `tls13`, `tls_net`, `url`, `ws`, `ws_wire` | Framing, resource limits, [TLS WebPKI validation](bench/test_tls_webpki.py) and [protocol fuzzing](bench/fuzz_wave2b_proto.py) |
| `Evolving` | `log`, `math`, `math3d`, `math_f32`, `stats`, `testing` | Cross-backend tests and boundary values |
| `Evolving` | `gfx`, `ui`, `web`, `webaudio`, `webaudio_abi`, `webgl`, `webgl_abi`, `webgl_const`, `window` | Headless rendering and [browser tests](bench/web_features.py) |
| `Evolving` | `alloc` | [Arena alignment, exhaustion and fixed-capacity vector tests](tests/qq/bounded_alloc.qq) |
| `Evolving` | `metal` | Native resource lifetimes, window teardown and buffer growth limits |
| `Evolving` | `html_cursor` | [Cursor tests](tests/qq/html_cursor.qq) cover resuming inside `title` and `textarea` |
| `Evolving` | `zstd` | [Frame, dictionary and decoded-byte limit checks](tests/qq/zstd.qq) |
| `Internal` | `fs_at`, `fs_ops`, `gzip_tables`, `h2_hdr`, `html_scan`, `http_host`, `map_hash`, `regex_glob`, `sort_radix`, `str_hex`, `str_int`, `str_scan`, `template_compile`, `template_html`, `tls_hs`, `toml_idx`, `toml_scalar`, `window_macos`, `xml_name`, `yaml_idx` | Package helpers with no public declarations. Check a file with `qq sigs --pub --no-deps std/fs_at.qq`. |

[`std/context`](std/context.qq) shares cancellation state across `Context.clone()` and worker threads. `with_cancel` adds a cancellation scope. A child observes cancellation of its parent. Cancelling the child leaves its parent and siblings alone. `wait_cancelled()` only waits for cancellation. Use `done()` or `err()` to include deadline expiry.

[`std/par`](std/par.qq) provides reference-counted `Shared<T>` and lock-protected `SharedLock<T>` handles. Workers can share a bounded `sync.Chan<T>` through `Shared<T>`.

[`std/signal`](std/signal.qq) supports `SIGINT`, `SIGTERM` and `SIGHUP` in POSIX C11, CGen and direct Linux executables. C11 and CGen map Windows console events to `SIGINT` or `SIGTERM`, though those events cannot wake a blocking `accept`. The interpreter accepts installation but does not report OS signals. C11 and CGen library outputs decline process-global handlers.

[`std/log`](std/log.qq) stores its global minimum level in `sync.Atomic`. `set_level` and `get_level` use `sync` without `state`. Structured events can transfer an owned `str.Buf` to a caller-provided `Sink`. The built-in helpers write one NDJSON line to stderr.

[`std/crypto`](std/crypto.qq) provides `hmac_sha256_into` and the streaming `HmacSha256` state. The one-shot function and `finish_into` method write a 32-byte tag into caller-provided storage without heap allocation. `fork` copies the state for independent suffixes. The [qq-hash benchmark](bench/apps/hash/) uses the streaming state to append an HMAC tag to its manifest.

[`std/gzip_enc`](std/gzip_enc.qq) offers levels 1, 6 and 9, with 6 as the default. One-shot inputs up to 9 bytes use fixed Huffman. From 10 to 65,535 bytes, the encoder compares the fixed and dynamic paths, which can also use stored blocks. Larger inputs use dynamic Huffman or stored blocks with 32 KiB of history across blocks. Streaming uses `encoder(level uint=6)`, emits dynamic-Huffman blocks with a stored-block fallback, and keeps 32 KiB of history plus up to 65,535 pending bytes. Compare decompressed bytes when checking a round trip.

[`std/gzip`](std/gzip.qq) verifies concatenated gzip members as a stream and can enforce a decoded-byte limit without retaining the full decoded output. The `qq-gzip` example exposes this as `-t INPUT|- [MAX_BYTES]`.

[`std/tls_net`](std/tls_net.qq) supports TLS 1.3 with either pinned raw Ed25519 server keys or WebPKI X.509 validation. WebPKI accepts RSA PKCS#1, RSA-PSS, ECDSA P-256/P-384 and Ed25519 certificate signatures. TLS `CertificateVerify` accepts RSA-PSS, ECDSA P-256/P-384 and Ed25519. WebPKI uses system trust, a PEM CA bundle or an OpenSSL hash directory. [`std/http_tls`](std/http_tls.qq) uses WebPKI validation for HTTPS. When you call `dial_x25519` or `dial_pq`, pass the server’s 32-byte Ed25519 public key as `server_pk`. The client checks the pin without validating a hostname or certificate chain. `dial_pq` uses the hybrid `X25519MLKEM768` exchange from [`std/pq`](std/pq.qq).

## Debug information and traps (`Evolving`)

To [debug the request report](docs/debugging.md) on Linux, run `qq build -g -O0 -t native -o app examples/latency/main.qq` from the repository root. The compiler marks the generated C with `#line` directives. Clang uses them to write DWARF debug information that maps instructions back to your qq source. Use `-t c11` to inspect the C itself.

Run `qq help dap` to check for the editor debug adapter. On older SDKs such as v0.8.21 without `dap`, open `app` directly in GDB. At a breakpoint, `info args` shows the parameter names you can use even when they differ from the source.

With `-g`, the direct Linux targets (`x86_64-linux`, `aarch64-linux` and `riscv64-linux`) write ELF function symbols and DWARF line tables. Debug traps on these targets show up to 64 frames with function names, files and lines. The interpreter also prints a stack trace on a trap.

Use `--profile` for a release build with symbols and frame pointers on supported binary targets. On Linux, look up a symbol address from `nm app` with `addr2line -f -e app ADDRESS`. On C11 and Linux ELF targets, `--strip-traps` omits trap locations and backtraces. Runtime checks still run.

## Exit-Code Contract (`Stable v0.7+`)

These codes cover the stable command surface. [Package commands](#package-manager-json-commands-evolving) can also exit `1` for usage errors.

- `0` means the command succeeded. This includes a clean check, successful package verification and a clean `qq serve` shutdown when its input closes. A test run with no failures succeeds even if no tests match or all are skipped. Check `total`, `passed` and the optional `skipped` count when you filter by name. Verification succeeds when `disproved` is zero, even if some obligations are `unknown` or `assumed`.
- `1` — Operational or program failure: lex/parse/type/safety/check errors, failed tests, files needing formatting under `qq fmt --check`, `disproved > 0` verification obligations, missing/unreadable source files, missing/ambiguous symbol query (`qq impact`, `qq sym`), failed package verification, or failed atomic `--fix` write/rollback.
- `2` — Invocation or CLI error: unknown flags, missing required arguments, invalid integer limits (for example `--stack-limit` overflow or missing value), or incompatible flag combinations (for example `--atomic` without `--fix`, or `--atomic --dry-run --fix`). When `--json` is passed to `check`/`c`, `safety`, `cost`, `sigs`/`s`, `map`/`m`, or `verify`/`v`, exit `2` emits `{"ok":false,"errors":[{"code":"E001","file":"<input>","line":1,"col":1,"msg":"..."}]}` on `stdout` with empty `stderr`.
- On success, structured `qq` commands with `--json` emit one JSON value on `stdout`. Timings and child test logs go to `stderr`, which stays empty for clean checks without timings and the exit-2 errors above. On failure, consult the command’s error format before decoding.

With `qq run`, an integer returned by `main` sets the program’s exit status. A status of `2` alone doesn’t tell you whether the command line was wrong.

Save `main() int: 2` as `status.qq` and run `qq run -t interp status.qq`. The program prints nothing and exits with status `2`. Replace the line with `main() uses io: print_u(2)` and run it again. This time it prints `2` and exits with status `0`.

## CLI JSON Envelopes

The schemas below apply to `qq` unless they explicitly name Stage 0. For example, `qqc sigs --json` labels function effects `effects` where `qq` uses `uses`, and `qqc test --jsonl` retains the Stage 0 stream of one object per case followed by a summary.

With `--json`, `sigs`, `map`, `verify`, `sym`, `refs`, `context` and their presets report load and parse errors with the `qq c --json` envelope `{"ok":false,"errors":[...]}` and exit 1. Type errors use the same envelope when the command runs the checker. If verification completes but disproves an obligation, it still exits 1 and returns the verification report.

`sym`, `refs` and `context` can answer queries when type checking fails. `sym --json` returns one object for a single declaration and an array for multiple declarations. The `sym` field of `context --json` follows the same rule. SDK file names in these results use `std/<module>.qq`. If the requested symbol is absent, `sym` and `context` with `--json` return `{"ok":false,"err":str,"query":str}` and exit 1. A reference search with no matches succeeds with `[]` or `0` under `--count`.

Consumers MUST tolerate additive fields on every JSON object, treat human-readable `msg` and `err` strings as display text, and route logic by boolean `ok`, diagnostic `code`, and documented keys. All `line` and `col` fields are 1-based. Each byte range `p: [start, end]` uses half-open UTF-8 byte offsets `[start, end)` into the unmodified source file.

### `qq c --json`, `qq check --json`, `qqc check --json`, & Legacy `qqc check --jsonl` (`Stable v0.7+` / `--jsonl` `Evolving`)

- The response is one object with `"ok": bool` and optional `"errors": [Diag]`, `"warnings": [Diag]`, `"fixed": uint`, `"edits": [Edit]` and `"dead": str`.
- `qq check --dead --json` reports unused project functions in `dead`. Use `--dead-deps` to include dependencies. Both options omit `dead` when the report is empty.
- A `Diag` has `{"code": str, "file": str, "line": uint, "col": uint, "msg": str}`. In this JSON report, `col` counts UTF-8 bytes from 1 on each line.
- The optional `mutation` and `binding` fields each have the form `{"file": str, "line": uint, "col": uint}`. For `E130`, `mutation` points to the write, move or close that invalidated a view. If several branches can invalidate it, the compiler gives one representative location. `binding` points to the local declaration or control-flow header, even after reassignment.
- For `E123`, `E130` and `E132`, the optional `timeline` lists events that explain the error. Each event has `{"kind": str, "file": str, "line": uint, "col": uint}`. Current kinds are `owner_created`, `borrow_origin`, `move_site`, `borrow_end`, `conflict_op` and `deferred_cleanup`. Show events in array order, even when locations repeat. If you close a `use` binding yourself, `owner_created` and `deferred_cleanup` can point to the same declaration, with `conflict_op` between them.
- An optional `origin` gives a related location with `{"file": str, "line": uint, "col": uint, "reason": str, "chain": [str]}`. Display `reason` as text. `chain` lists the functions along the call path and can be empty. For `E105` on a protected length access, `mutation` and `origin` can point to the same place.
- For `E107`, `E108`, `E109` and `E115`, the optional `"suggest": {"p": [uint, uint], "s": str}` gives the byte range and replacement for a unique single-edit spelling correction.
- Both `qq` and `qqc` can include `"level": "error"|"warning"` and `"fix": {"line": uint, "p": [uint, uint], "old": str, "new": str}`. These two fields are `Evolving`. Use `fix` to show a proposed change. Cross-compiler tools MUST apply changes from the top-level `edits` array. Recheck the result.
- `qq check --fix --dry-run --json` (`Stable v0.7+`): Runs one repair pass without modifying files. When edits are available, the response includes `"fixed": uint` and `"edits": [{"file": str, "p": [uint, uint], "s": str}]` in descending byte-offset order per file so consumers can replay edits sequentially on original bytes. `--fix` repairs selected `E017` blocks, `E104`, `E105` and `E112`. If an `E105` lists `mem` among the missing effects, the compiler reports the full set without offering an edit for that diagnostic. For a redundant `:` before a braced statement block, the edit replaces that byte with an empty string or one space to keep adjacent tokens separate. The same repair applies to `peek() uint: { buf byte[64]; buf[0] as uint }` because the explicit scalar result rules out an anonymous record. Ambiguous record literals receive no such edit. It never applies `"suggest"` spans automatically. `qq check --fix --atomic` rechecks repaired files in memory before publishing writes with best-effort multi-file rollback on write failure.
- Read-only checks resolve a missing `std/NAME` or `std/NAME.qq` root through the SDK, as in `qq serve`. An existing literal path takes precedence. All `--fix` modes, including previews, use only the requested paths or manifest roots.
- Legacy `qqc check --jsonl` (`Evolving`, Stage 0 only) emits nothing on clean success. If there are diagnostics, it streams one `Diag` JSON object per line in discovery order followed by an optional `{"fixed": uint, "edits": [Edit]}` summary line.

### `qq explain E130 [--json]` (`Evolving`)

Look up one registered `E` code with three decimal digits. The compiler reads its built-in guidance without loading a project. `qqc explain` delegates to `bin/qq`. JSON success returns `{"ok":true,"code":str,"level":"error"|"warning","msg":str,"action":str}`. Treat `action` as guidance and recheck any change. Unallocated codes return `{"ok":false,"err":str,"query":str}` with exit `1`. Invalid syntax returns the `E001` invocation envelope with exit `2`.

### `qq safety --json` (`Stable v0.7+`)

- Load and parse errors return `{"ok":false,"errors":[Diag]}` without counters. After parsing, one object covers the requested modules and their dependencies. It has the form `{"ok": bool, "unsafe_blocks": uint, "trust_arena": uint, "uses_mem": uint, "uses_mmio": uint, "uses_state": uint, "root_unsafe_blocks": uint, "root_uses_mem": uint, "root_uses_mmio": uint, "root_uses_state": uint, "root_extern": uint, "extern": uint, "axioms": uint, "ownership_errors": uint, "possible_leaks": uint, "unchecked_operations": uint|null, "unresolved_obligations": uint|null, "reachable_trust_count": uint|null, "reachable_extern_count": uint|null}` plus optional `"errors": [Diag]` and `"warnings": [Diag]`.
- `--tests` includes development dependencies and follows calls from tests in the requested files. The files must belong to one project.
- When the project declares native links, `--json` can include `native_link`. Each entry has a string `package` and string arrays `libs`, `pkg_config`, `search`, `c_sources` and `include_dirs`. An entry that requests installed headers also has `pkg_config_headers`, an array of module names. The report shows declarations without running `pkg-config` or the linker.
- `unsafe_blocks` counts `trust` blocks, `trust arena` blocks and `@zero_valid` declarations. Each test that directly calls a `mem` or `mmio` builtin outside those blocks adds one, even without `--tests`. `trust_arena` counts just the arena blocks.
- `uses_mem`, `uses_mmio` and `uses_state` count functions and methods that declare each effect. This includes external functions and interface methods. A test also counts once per effect for direct calls to `mem` or `mmio` builtins outside a trust block.
- `extern` counts external function declarations. The corresponding `root_` fields cover only the requested files, including unused code. They exclude imports.
- `root_unresolved_obligations`, `std_unresolved_obligations` and `dependency_unresolved_obligations` split `unresolved_obligations` by source. The compiler counts SDK code under `std`, other requested files under `root` and remaining imports under `dependency`. Each count is an unsigned integer when checking succeeds. Their sum equals `unresolved_obligations`.
- The optional `root_unresolved_locations` field gives source locations for the checks counted in `root_unresolved_obligations`. Each row has `file`, `line`, `column`, `kind` and `span`. Line and column start at 1, and columns count UTF-8 bytes. A span is a pair of zero-based UTF-8 byte offsets with an exclusive end. A missing column or byte range is `null`.
- `root_unresolved_locations` is `[]` when no root checks remain unresolved and `null` when a parsed program fails checking. Load and parse errors omit it, as does v0.8.21.
- When checking succeeds (`unchecked_operations` is non-null), the object also includes `"mem_calls": uint`, `"raw_pointer_ops": uint`, `"mem_casts": uint`, `"global_accesses": uint`, `"proved": uint`, `"disproved": uint`, `"assumed": uint`, `"reachable_trust_count": uint`, `"reachable_extern_count": uint`, `"reachable_trust_sites": [ReachTrustSite]`, and `"reachable_externs": [ReachExtern]`, satisfying `unchecked_operations == mem_calls + raw_pointer_ops + mem_casts` (`mem_calls` includes calls with `mmio` and `global_accesses` is separate), `reachable_trust_count == len(reachable_trust_sites)`, and `reachable_extern_count == len(reachable_externs)`.
- Reachability starts at `main` when present. For a library it starts at public and `pkg` functions and methods in the requested root files, including generic declarations with no concrete instance. Private names and methods on private receivers are not entry points. If the library has no entry points, root `test` blocks take their place. Both modes include startup global initializers with side effects. The library scan follows named references in generic source and includes branches that a specialization can remove. Calls that depend on a type argument need a concrete instance to resolve. Each `ReachTrustSite` is `{"fn": str, "file": str, "line": uint, "trust_blocks": uint, "trust_arena": uint, "uses_mem": bool, "is_std": bool}` (deduplicated per source declaration across generic specializations, sorted deterministically by `(file, line, fn)`), and each `ReachExtern` is `{"symbol": str, "c_name": str, "file": str, "line": uint}` (sorted deterministically by `(file, line, symbol, c_name)`). File paths are normalized to relative or `std/...` paths without host `/Users/` or `/tmp/` prefixes.
- A `ReachTrustSite` with a declared or inferred `mmio` effect also includes `"uses_mmio": true`. Other sites omit this field.
- When checking fails, the compiler skips verification and reachability. `unchecked_operations`, `unresolved_obligations`, its three source counts, `reachable_trust_count` and `reachable_extern_count` are `null`.
- Read `ok` and the exit status for the overall result. A source error, a disproved obligation, a native link configuration error (`link_error`) or a failed policy sets `ok` to `false`. Strict consumers MUST inspect `unresolved_obligations`, `assumed`, `reachable_trust_count` and `reachable_extern_count` separately. Each can be nonzero on a successful run.
- Policies cover all loaded modules, including dependencies and the standard library. `--require-proved` rejects unresolved or assumed obligations. `--deny-extern` rejects external function declarations even when unused. `--max-trust N` limits `unsafe_blocks` to `N`.
- With a policy enabled, `policy_failures` lists the flags whose checks failed. It is `null` if source checking fails. The field is absent if you request no policy or if loading or parsing fails.

Save `identity(n uint) uint ens ret>n: n` as `identity.qq` and run `qq safety --json --require-proved identity.qq`. The function promises a value greater than `n` and returns `n` itself. You get `"disproved":1`, `"ok":false` and exit status 1. Change `ret>n` to `ret>=n` and run it again. The check passes. Neither run leaves an unresolved or assumed obligation, so both reports show `"policy_failures":[]`.

### `qq audit --json` (`Evolving`)

The audit counts source declarations, blocks and calls, including unused code. On success, the summary fields are `files`, `lines`, `trust`, `trust_arena`, `uses_mem`, `uses_mmio`, `asm_u32`, `extern`, `axioms` and `tcb_files`. Use `--summary` for totals alone or `--no-deps` to count only the requested files.

Without `--summary`, the object also has an `items` array. Each item contains `file`, `line`, `kind` and `name`. Three kinds contribute to `trust`.

- `trust` for each `trust` block.
- `zero_valid` for each `@zero_valid` declaration.
- `test_trust` once per test that directly calls a `mem` or `mmio` builtin outside a trust block.

The other kinds are `trust_arena`, `uses_mem`, `uses_mmio`, `asm_u32` and `extern`. For the same modules, add `trust` and `trust_arena` to get `unsafe_blocks` in [the safety report](#qq-safety---json-stable-v07).

Suppose a test calls `load` twice and `volatile_load` once outside a trust block. It adds one `test_trust`, one `uses_mem` and one `uses_mmio`.

### `qq cost --json` (`Stable v0.7+`)

- Success envelope: `{"ok": true, "functions": [FnCost]}` covering all checked functions, generic specializations, lambdas, and tests declared in the directly requested root files (omitting synthetic compiler drop helpers).
- `--fn NAME` selects a single declaration across all loaded modules using the same names as `qq impact`. A generic yields all checked specializations, possibly none. Pass an exact, module-qualified `name` from a generic row to select that specialization alone. Queries never create new specializations. When loaded modules declare types with the same name, their labels include module qualifiers, also inside nested type arguments. Copy names from the current check. If two checked functions still print identically, both `cost --fn` and `ownership` report ambiguity. Missing or ambiguous names return `{"ok":false,"err":str,"query":str}` with exit `1`.
- For generic specializations and results containing owned closures, `return_type` shows the checked result. For example, two `par.spawn` calls can return `Future<uint>` and `Thread`. The exact `name` selects a specialization even when two results share a display label.
- `FnCost` base fields: `{"file": str, "line": uint, "col": uint, "kind": "fn"|"lambda"|"test", "name": str, "inferred_effects": [str], "frame_est_bytes": uint, "stack_est_bytes": uint|null, "alloc_sites": uint, "realloc_sites": uint, "has_indirect_call": bool, "calls_extern": bool}`.
- `"stack_est_bytes"` uses the `--stack-limit` static call-chain model (excluding runtime startup and `extern` frames) and becomes `null` on recursion or unresolved indirect calls. `"alloc_sites"` and `"realloc_sites"` count direct builtin call sites in the function body, not runtime execution counts or callee allocations.
- If checking fails, `qq cost --json` exits with status `1` and returns `{"ok":false,"errors":[Diag]}`. When the only errors concern ownership or undeclared effects (`E105`), the report also includes the `functions` array. Check `ok` before using the estimates.

### `qq impact NAME [--tests] [--count] --json` (`Stable v0.7+`)

- Without `--count`, the command emits a JSON array `[ImpactRow, ...]` ordered by shortest static dependency depth, where each `ImpactRow` is `{"file": str, "line": uint, "col": uint, "depth": uint, "kind": "fn"|"test", "name": str}`. Edges cover direct calls, global initializers, function values, interface conversions, and compiler-generated helpers. The analysis may miss dynamic dispatch targets.
- With `--count`: emits the non-negative integer total on `stdout`.
- On missing or ambiguous symbol query: emits `{"ok": false, "err": str, "query": str}` with exit `1`. On check error: exits `1` with check diagnostics.

### `qq ownership NAME [--full] [--json]` (`Evolving`)

`qq ownership Buf.as_str --json std/str.qq` emits `{"ok":true,"name":"str.Buf.as_str","params":["self"],"return_owning":false,"return_from":["self"],"arena_from":[],"may_mutate":[]}`.

- `--full` adds the `sig` spelling used by `qq find` and the fields of the matching `qq cost --fn NAME` record except `kind`. `inferred_effects` comes from the checker. The signature shows the source declaration. `alloc_sites` and `realloc_sites` count direct sites only. Both can be zero when a callee allocates. A `null` stack estimate means the call chain has no known bound.
- `params` lists the receiver, if any, followed by parameters in declaration order. The other arrays use the same names and order.
- `takes_ownership` lists explicit by-value parameters of owning type, including optional owners. Ownership transfers when the call starts, even if it returns an error. The list excludes `self`, pointers and slices. An empty list is omitted.
- `return_owning` classifies the result type. An optional owner still has an owning type when the runtime value is `none`. `return_from` lists possible input dependencies, including borrows and transfers. `arena_from` lists possible arena sources. `may_mutate` lists inputs flagged by the checker's parameter mutation summary. An empty array alone cannot establish independence or purity.
- For generic specializations and results containing owned closures, brief and `--full` output include the same `return_type` as `qq cost`. For the [progress example](SPEC.md#function-pointers-and-closures), text shows `return_type=<closure(b byte) uint uses alloc>` and JSON includes `"return_type":"<closure(b byte) uint uses alloc>"`. For a closure, the label describes invoking it. The `--full` signature and effects still describe the function that returns it.
- Optional `may_store` lists parameter dependencies the checker found for writes through an input. For `View.set(s str): src=s`, the entry `{"into":"self","from":["s"]}` means the receiver may retain a view of `s`. `arena_from` identifies arena sources within `from` when present. Destinations and sources follow declaration order. A missing entry does not prove that a parameter cannot escape.
- Optional `scalar_only` lists inputs whose mutations the checker confined to scalar fields. Optional `return_field` names the receiver field that supplies a returned byte view. For example, `qq ownership Reader.take --json std/bytes.qq` reports `"scalar_only":["self"]` and `"return_field":"src"`. A missing key means the checker offers no such proof. A caller must still preserve the storage that backs the view.
- For generics, copy the exact `name` from a `qq cost --fn NAME` row, for example `qq ownership 'main.id<uint>' --full --json main.qq`. The signature retains the declared type parameters. Ownership and cost reflect the checked type arguments. Quote the label as one shell argument. In `qq serve`, use the label directly, including any spaces within type arguments.
- Qualify ambiguous names with the receiver or module. Missing or ambiguous names, bare generic declarations, unavailable summaries and functions with more than 63 explicit parameters return `{"ok":false,"err":str,"query":str}` with status 1. Invalid arguments exit with status 2.
- When the only errors concern ownership or undeclared effects, you can still request a computed summary. The query returns `"ok":true` and exits with status 0. The optional fields `ownership_errors` and `effect_errors` count ownership diagnostics and `E105` diagnostics across the loaded program. A zero count is omitted. Other check failures return the usual diagnostic envelope with status 1.

### `qq find [--all] TERMS... --json` (`Evolving`)

- Returns up to 20 public standard library declarations by default (or every matching declaration with `--all`) as an array of `{"mod": str, "name": str, "line": uint, "sig": str}`. Plain text output adds a `... (+N more of M, use --all or narrow query)` line whenever matches are truncated. Fallible functions can also include `"errs": [str]` with error tags or `["*"]` for an unspecified set. Line numbers start at one. Method names include their receiver. An empty array means no match.
- Explicit batches, such as a comma-separated list or two or more arguments containing spaces, return one `{"query": str, "hits": [Hit]}` object per distinct query after deduplication. A batch reduced to one unique query returns the usual flat array. Bare words are combined as one AND query. If that search has no hits, qq returns per-argument objects only when at least two distinct arguments match.
- Terms separated by whitespace must all match. Matching uses ASCII case-insensitive word prefixes in module names, declaration names, signatures and attached documentation. Exact names rank highest, with matching case first. Module prefixes get more weight when the documentation also names that module. After literal hits, `buffer`, `string`, `vector`, `source`, `output` and `destination` can also match `Buf`, `str`, `Vec`, `src`, `out` and `dst` (or `out`) respectively as complete names or signature words. Ties follow module and source order. Search uses parsed declarations and does not infer effects or prove claims in comments.
- A module read or parse failure gives `{"ok": false, "err": str, "query": str}` and exit status 1. Empty queries and unknown flags give E001 and exit status 2.

### `qq lint [--fix] [--json]` (`Evolving`)

- Lint checks named roots or the project entry. It reports `E131` ownership warnings, `L001` for unreachable functions, `L002` for trailing whitespace and `L003` for a missing final newline. JSON diagnostics use the `warnings` array. Lint warnings return exit status 1 without entries in `errors`.
- `--fix` repairs trailing whitespace and final newlines after a clean recheck. It does not repair `E131` or unreachable functions. JSON includes `fixed` when formatting repairs are applied.

### `qq sigs --json` / `qq s --json` (`Stable v0.7+`)

Which types declare that cleanup can handle a zero value? Save this as `types.qq`.

```qq
struct Point: x,y uint
@zero_valid struct Counter: n uint
Counter.close() uses io: print_u(n)
@zero_valid enum State: Idle, Busy
```

Run `qq sigs --json types.qq`. Look for `"zero_valid":true` on `Counter` in `structs` and on `State` in `enums`. Remove `@zero_valid` from `State` and run the command again. The field disappears from `State`.

The field records an explicit declaration. Its absence tells you only that the author left off the annotation. For example, a zeroed `Point` needs no cleanup.

- `qq s --json` and `qq sigs --no-deps --json` list only the files you requested. They skip type checking and include `_` and `pkg` declarations unless you pass `--pub`. They can read imported files to expand an error alias. If an imported file is missing or fails to parse, you may see the alias as written in the source.
- `qq sigs --json` and `qq s --layout --json` check the program and omit private and package-only functions. For inferred effects, including those of private helpers, use `qq cost --json`.
- Stage 0 `qqc sigs --no-deps` still checks dependencies and limits the output to the requested roots. `qqc s` delegates to `qq`.
- The result is `{"modules": [ModSig]}`. Each `ModSig` has `"name": str`, optional `"file": str` (with `--lines`), and optional arrays `"consts"`, `"globals"`, `"enums"`, `"structs"`, `"ifaces"`, `"err_aliases"` and `"fns"`.
- Each `"enums"` entry contains `{"name": str, "variants": [str]}` with optional `"tagged": true`, `"non_exhaustive": true`, `"zero_valid": true`, `"type_params": [str]`, `"payloads": [{"name": str, "fields": [{"name": str, "ty": str}]}]` (payload metadata is additive while `"variants"` stays a flat list of names), optional `"size": uint` / `"align": uint` (with `--layout`), and optional `"line": uint` (with `--lines`).
- Each `"structs"` entry contains `{"name": str}` with optional `"packed": true`, `"zero_valid": true`, `"type_params": [str]`, `"fields": [{"name": str, "ty": str, "offset"?: uint, "pkg"?: true}]`, `"size": uint`, `"align": uint`, and `"line": uint`. With `--pub`, package-visible fields are omitted.
- Each `"ifaces"` entry has a `"name"` and an optional `"methods"` array in declaration order. Each method has a `"name"` and the same optional `"params"`, `"ret"` and `"uses"` fields as a function. With `--lines`, the interface and each method include a one-based `"line"`.
- `"fns"` entries: `{"name": str}` (methods formatted as `"Recv.method"`) plus optional `"type_params": [str]`, `"params": [{"name": str, "ty": str, "use"?: true, "default"?: str}]` (receiver type params listed before method type params), `"ret": str`, `"errs": [str]`, `"uses": [str]`, `"trust": true`, `"arena": true`, and `"line": uint`.
- A parameter includes `"default"` only when the declaration supplies a default argument. Its value is the expression formatted for display, such as `"2 + 3"` or `"false"`. Use key presence to detect a default. Spelling can differ from the source and complex expressions can be abbreviated.
- Optional `req` and `ens` fields contain arrays of contract expressions in declaration order in both parsed and checked output. Empty arrays are omitted. These display expressions preserve grouping for supported forms and may abbreviate complex expressions or nesting beyond 16 levels with `...`.
- Checked signatures use the same display label for owned closures in non-generic results (`ret`) and globals (`ty`), including type arguments such as `Box<<closure(n) uint uses alloc>>`. Full maps use it for non-generic results (`r`). Distinct closure types can share a label. You cannot write it as a type annotation.
- Parse-only signatures omit inferred results. Checked signatures and full maps also omit inferred generic results. At a resolved generic call, LSP hover and signature help retain the declared parameters and show the checked result, errors and effects for that call.

### Typed error payloads (`Evolving`)

An error can carry the byte offset where parsing stopped. Save this as `offset.qq` and run `qq run -t interp offset.qq`. The assertion passes without printing anything.

```qq
type Read=eof|bad(uint)
read() uint!Read: fail bad(3)
recover() uint: read() catch {bad(n): n,eof: 0}
main(): assert(recover()==3)
```

`qq sigs --json offset.qq` lists the tags and their payload types. Here `Read` has `"tags":["bad","eof"]` and `read` has `"errs":["bad","eof"]`. Both include `"err_payloads":{"bad":"uint"}`. This optional object maps only tags with payloads to their displayed types. Checked generic signatures can keep alias names and type parameters. An unspecified error set can appear as `["*"]`.

A payload can be a number, a record, an enum or an owner such as `str.Buf` or `Vec<T>`. Use a self-contained value or static text. Copy borrowed data into an owner before raising the error.

`fail msg(buf)` moves `buf` into the error. `?` passes it on. A handler such as `catch msg(b): b.len` owns `b` and closes it when the handler exits unless it moves the value on. A handler that discards the payload, such as `catch _: 0`, closes it before the handler body runs.

Functions, methods and callbacks can return typed errors. Give a fallible callback a nonempty error set. In the example above, replace the last two lines with these to pass `read` as a callback.

```qq
recover(f Fn() uint!Read) uint: f() catch {bad(n): n,eof: 0}
main(): assert(recover(read)==3)
```

A global initializer must handle a typed error with `catch`. If one escapes `main` or a test, the runner closes the payload and reports the tag.

### `qq map --json` / `qq m --json` (`Stable v0.7+`)

`qq m` is short for `qq map --summary`. It parses the files it finds and counts public structs, enums, functions and methods. The full map and summaries with `--json` or `--dead` also run the checker. A plain summary can succeed while `qq m --json` reports an unknown module or an undefined function.

On success, both JSON forms return `{"mods":[ModMap]}`. Each entry has a module name `"m": str` and can list dependencies in `"e": [str]`. Use `--no-edges` to omit `e`. With `--dead`, the outer object can also include a text report in `dead`.

- `qq map --json` lists public structs in `S`, enums in `E`, constants in `C` and functions and methods in `fn`. Empty arrays are omitted. With `--lines`, the optional object `l` maps each name to its one-based declaration line.
- Each entry in `fn` has the form `{"n": str, "a": uint, "r"?: str, "err"?: str, "u"?: str}`. The name `n` includes the receiver for methods. The arity `a` excludes the receiver. Optional fields give the result type `r`, error tags or `"*"` in `err` and comma-separated declared effects in `u`.
- `qq m --json` gives the counts `S`, `E` and `fn`. It omits zero counts, constants and line numbers, even with `--lines`.

Try `qq map --lines --json -m report examples/latency/main.qq` from the repository root. Look for `WINDOW` in `C` and `"summarize":28` in `l`. The declaration starts on line 28. The [debugger example](docs/debugging.md) stops inside the function on line 30. Now run `qq m --lines --json -m report examples/latency/main.qq`. You get two structs and three functions, including the two methods.

### `qq verify --json` / `qq v --json` (`Stable v0.7+`)

- Envelope: `{"proved": uint, "disproved": uint, "unknown": uint, "assumed": uint, "elidable": uint, "cert": str}` plus optional `"obligations": [{"fn": str, "line": uint, "kind": str, "status": "proved"|"disproved"|"unknown"|"assumed", "detail"?: str}]`.
- `"cert"` is a deterministic 64-hex SHA-256 digest of the verified function/extern inputs and obligation results (not a formal proof object). `--brief` / `qq v --json` filters `"obligations"` to unresolved/disproved items while keeping top-level counts intact.
- `--root-only` keeps obligations from selected files and obligations without a file. The `"omitted"` object counts hidden obligations by status after any `--brief` filter. The global counts, certificate, exit status and SMT export stay the same.

### `qq verify --snapshot` and `qq verify --baseline FILE` (`Evolving`)

Save `answer() uint ens ret==42: 42` in `answer.qq`. Record the proofs before you edit the file.

```sh
qq verify --snapshot answer.qq > proofs.json
```

A snapshot writes JSON even without `--json`. It records existing disproofs and exits 0 if verification completes.

```json
{"format":"qq-verify-1","groups":[{"file":"answer.qq","fn":"answer","kind":"ens","proved":1,"statuses":["proved"]}]}
```

Groups sort by `file`, `fn` and `kind`. Each `statuses` array lists the obligations in order. Each entry is `proved`, `disproved`, `unknown` or `assumed`. The `proved` count covers just that group. Moving a function down a few lines leaves its group unchanged.

Change the final `42` to `41`. Compare from the same directory with the same files and the same `--root-only` and `--no-tests` settings.

```sh
qq verify --baseline proofs.json --json answer.qq
```

```json
{"ok":false,"regressions":[{"file":"answer.qq","fn":"answer","kind":"ens","ordinal":0,"from":"proved","to":"disproved"}]}
```

The comparison exits 1 because the return value now breaks the postcondition. If nothing regressed, it exits 0 and returns `{"ok":true,"regressions":[]}`, even if a disproof remains. Each regression identifies the group by `file`, `fn` and `kind`.

- For equal group sizes, `ordinal` is the zero-based position in `statuses`. The fields `from` and `to` show a change from `proved` to `unknown` or a new disproof.
- When the size changes, the comparison allows for insertions and removals. Each disproof needs a matching disproof in the baseline. A regression reports `proved_before`, `proved_after`, `disproved_before` and `disproved_after`. If the counts alone allow a match but the order rules it out, the entry also includes `"reason":"obligation_order"`.

An unreadable or invalid baseline exits 2. With `--json` you get the `E001` error envelope and no `regressions` field.

### Build receipts

`qq verify --json` reports what the compiler can prove about contracts, bounds and division in your source. To check the bytes the compiler emits, add `--verify-output` to a build. Try this from the repository root.

```sh
qq build --release -t x86_64-linux --verify-output --receipt - -o hello examples/hello.qq
```

The compiler checks the machine code before writing `hello`. The `-` after `--receipt` sends one JSON object to standard output. Use `--receipt build.json` to save it instead.

- Look for `"backend_verified": true`. If you leave out `--verify-output` in the example above, you get `"backend_verified": false`.
- Compare `artifact_bytes` and `artifact_sha256` with the size and SHA-256 digest of the file you ship. For `web` and `wasm-web`, these fields cover only `app.wasm`.
- Record the SDK or source revision alongside the receipt. The `compiler` field gives the version string.
- For a native build with `--cpu`, `cpu` records the requested instruction set (`host` for `--cpu=host` or `--cpu=native`). `target_cpu` and `target_features` come from Clang. Without `--cpu` the receipt omits all three fields.

You can check direct executables for Linux, macOS and Windows. The Clang build (`-t native`) rejects `--verify-output`.

For raw images, use `aarch64-raw`, `riscv32-raw` or `thumbv7em-raw`. On these targets, `--stack-limit` also runs the verifier.

For `wasm32`, `wasm32-wasi` and `web`, qq checks the module structure. Your engine still validates the module.

To check a test driver before running it, choose a direct target you can run. On x86-64 Linux, try `qq test -t x86_64-linux --verify-output --json examples/frames.qq`. With Node.js, you can also use `-t wasm32` or `-t web`. Run documentation tests (`--doc`) and tracing (`--trace`) separately.

### `qq test --json` / `qq t --json` / `qq d --json` (`Stable v0.7+`)

- Envelope: `{"total": uint, "passed": uint, "failed": uint}` plus optional `"skipped": uint` (present when `skipped > 0`, e.g. unsupported tests with `-t interp`) and optional `"cases": [{"file": str, "name": str, "skipped"?: true, "ok": bool}]`.
- Stage 0 `qqc test --json` uses the same envelope. A case can also include `detail`. Use `qqc test --jsonl` for the legacy stream with `test` in place of `name` and a final `"summary":true` record.
- Explicit files select only tests declared in those roots. With no files, `qq test` selects the manifest entry and all `.qq` files under the configured source directory in path order. Discovery skips symbolic links and stops with an error above 64 levels or 4096 files. Both `-k substr` and `--filter substr` select names containing `substr` before test-driver generation. Each root is still checked when no tests match. With `--json`, child test output goes to `stderr`.
- `--affected`, `impact`, `ownership` and `cost --fn` try canonical names first. A qualified name can also use an explicit import alias if every use of the alias across the loaded modules resolves to one module.
- `--affected NAME` accepts one root or the manifest entry. It selects tests in that root and its imports with a static dependency on the function or method, following the same transitive paths as `impact --tests` including generated cleanup. Results identify the file declaring each test. A call through a known local function pointer or a known field of a local record keeps the dependency on its initializer. Unknown calls conservatively retain possible callers among root tests. An affected startup initializer keeps all root tests. `-k` further filters by name. Missing or ambiguous symbols fail with an `<affected>` case. Qualify the name with its module or receiver.

**Reading a coverage report.** `qq test --coverage --json` adds a `coverage` object. The outer `total` counts tests. Inside `coverage`, `total` counts sites and `hit` counts how many the tests reached. `percent` rounds down to a whole number. It’s `null` when there are no sites.

Run `qq test -t interp --coverage --min-coverage 50 --json greeting.qq` on [the first program](SPEC.md#a-program-and-a-test). One test passes and reaches two of the four sites. The report is complete at 50% coverage.

| Try this | `coverage.complete` | `coverage.minimum_met` | Exit code |
| --- | --- | --- | --- |
| Keep the minimum at 50 | `true` | `true` | `0` |
| Raise it to 51 | `true` | `false` | `1` |
| Add `-k absent` to select no tests | `false` | `null` | `1` |

Check the exit code even when `failed` is zero. Without `--min-coverage`, the report omits `minimum` and `minimum_met`.

### `qq update --json` (`Evolving`)

On success, `qq update --json` exits 0 and prints `{"ok":true,"changed":bool,"version":str}` with the installed version. Add `--check` to query the latest release without installing it. The reply then includes `"available":str` and `"changed":false`. Use `--version X.Y.Z` to install a specific release. You cannot combine `--check` and `--version`.

Treat a nonzero exit as failure. Reported errors use `{"ok":false,"err":str}`. Diagnostic text goes to stderr.

### Package Manager JSON Commands (`Evolving`)

`qq init [--lib] NAME --json` returns `{"ok":true,"dir":str,"lib":bool}`. The directory string preserves the requested spelling. Errors return `{"ok":false,"err":str}` with exit `2` for invalid arguments or `1` for filesystem failures. These JSON responses leave stderr empty. Existing source files are preserved. Existing manifest behavior stays compiler-specific, with the selfhost rejecting a present manifest and Stage 0 preserving app manifests. Selfhost help requests use human-readable output. Stage 0 retains its usage error for `init --help --json`, encoded as JSON with exit `2`.

- `qq list --json` returns an array of locked packages with `name`, `ver`, `sha`, `uses` and an optional `deps` array of dependency names. It checks the hash and effects of each cached package before printing any rows. If a tree is missing, its row includes `"cached":false` and `uses` comes from the lockfile. The text listing marks these rows `[uncached]`.
- `qq info NAME --json` requires a cached package and checks its hash and effects. It returns a list entry with a full `sha256`, the resolved `commit` when available for Git, and optional `sigs` (an array of signatures). `sha` is the first 12 hex digits of `sha256`.
- For a module with more than 40 public functions, `sigs` lists a count in place of those functions. Public constants and types still appear. Use `qq info NAME --module MODULE --json` to list just that module’s public signatures. The hash and effects still cover the whole package. A missing or private module returns `{"ok":false,"err":"module_not_found:MODULE"}` and exits with status 1.
- `qq add SOURCE --json` and `qq get SOURCE --json` return `{"ok":true,"pkgs":[...]}` for the requested packages. Each row has the same fields as `info` except `sigs`. With `--dry-run` the response is `{"dry":true,"pkgs":[...]}`. A preview can populate the cache but leaves `qq.toml` and `qq.lock` unchanged.
- `add`, `get` and `rm` stage changed manifest and lock contents before publishing. They check the revisions read during resolution and attempt to restore already-published proposals after a write failure. A failed restoration appends `rollback_fail:<file>` to the reported error. Byte-identical files retain their metadata. Changed files request mode `0600`, subject to umask, and other file metadata is not preserved. Publication uses per-file replacement, and concurrent writers require external coordination. Process crashes can leave partially published metadata.
- `qq sync --json` returns `{"ok":true,"n":uint,"cached":uint,"fetched":uint}`. An invalid manifest fails before resolution. If present, `name` and `version` must be strings with a valid project name and semantic version. Each entry under `[deps]` takes a quoted version, `"latest"` or a single-line inline table. With `--locked`, success requires an existing matching lock and a complete cache. `fetched` is zero.
- `qq pkg-verify --json` checks the manifest against the lockfile, including dependency edges, local sources, cached tree hashes and package effects. A project with no dependencies can omit the lockfile. Success returns `{"ok":true,"n":uint}`. Cache errors return `{"bad":[{"name":str,"err":str}],"ok":false,"n":uint}` with exit `1`. Other mismatches use the package error format below.
- `add` (including `--dry-run`), `sync` and `pkg-verify` check [dependency permissions](SPEC.md#native-inputs-and-dependency-permissions) in the root `qq.toml`. A missing grant for `trust`, `mem` or `extern` gives `{"ok":false,"err":str}` and exit `1`. Importing the dependency can also give `E105` during `qq check`. `list` and `info` can still describe a package when its grant is missing.
- Package command errors use `{"ok":false,"err":str}` with a nonzero exit. Usage errors can exit `1` (`qq add --bad --json`) or `2` (`qq cache bogus --json`). Check the status before reading a success response.

## Persistent `qq serve` Protocol (`Stable v0.7+`)

`qq serve [files...]` runs a single read-only query process until `stdin` reaches EOF. While inputs are unchanged, it can reuse checked results and the reverse call graph. After a source edit, it can reuse parsed modules. The next semantic query rechecks the changed program.

- **Framing** uses one plain UTF-8 request per line on `stdin`. End each line with `\n` or `\r\n`. The limit is 4096 bytes per request, including any `\r` but excluding `\n`. Each request gets one JSON object on `stdout` followed by `\n`. Closing `stdin` (EOF) also submits a final nonempty line without a newline. The server flushes pending replies and exits with status `0`.
- **Project selection** starts in the working directory when you run `qq serve` without file names. For each project query, qq looks for `qq.toml` there and then in parent directories. If you add a closer manifest, the next query uses its entry file. A missing manifest or entry file gives `{"ok":false,"err":str}`. You can still use `find`.
- **Supported requests**
  - `c` returns the exact `qq c --json` object.
  - `safety` returns the exact [`qq safety --json`](#qq-safety---json-stable-v07) object. If the program parses but fails type checking, you still get the source counts and diagnostics. Fields such as `unchecked_operations` and `unresolved_obligations` are `null`.
  - `cost [--fn NAME]` returns the corresponding `qq cost --json` object.
  - `s` returns `{"ok":true,"out": str}` with the signatures of the requested files. You can still read their signatures when an imported file has a syntax error.
  - `x NAME [-b N | --bytes N]` returns `{"ok":true,"out": str}` with the definition, callees and references from `qq x NAME`. The optional limit is `N` UTF-8 bytes (`N >= 4`). The suffix `...\n` marks truncation. A missing name gives `{"ok":false,"err":"not found"}`.
  - `complete FILE:LINE:COL [-b N] [--after K]` returns `{"ok":true,"out":[...]}` with completion rows (since 0.8.25). Count lines and UTF-8 byte columns from 1. Place the cursor just after `.` to list members. Each row has a `label` and a numeric `kind`.
  - `refs NAME [--count]` returns `{"ok":true,"out":[...]}` with the same direct reference rows as `qq refs NAME --json`. Each row has `file`, `line`, `col`, `in` and `src`. With `--count`, `out` is the number of rows. A missing name gives an empty list or zero.
  - `impact NAME [--tests] [--count]` returns `{"ok":true,"out": [ImpactRow]}` or `{"ok":true,"out": uint}` (with `--count`).
  - `ownership NAME [--full]` returns the corresponding `qq ownership` JSON object directly (`Evolving`).
  - `find TERMS...` returns `{"ok":true,"out":[...]}` with the same ranked rows as `qq find --json`. Send plain whitespace-separated terms, for example `find parse decimal`. The search covers the entire standard library even if the project fails to load. The session reuses the index only while module paths and file contents still match. Missing terms or flags return `{"ok":false,"err":"expected find TERMS..."}`.
- **Completion pages** use `-b N` or `--bytes N` (`N >= 40`) to limit the entire reply to `N` bytes, including the final `\n`. Rows stay whole. If more rows remain, `next` tells you how many you have read in total. For `"next":3`, add `--after 3` to the original request. The last page has no `next`. Start over after a source edit.
- If the next row or an error reply cannot fit on its own, `complete` returns `{"ok":false,"min":M}` without `err` or `errors`. Keep the same position and offset and raise the limit to at least `M` bytes. If `K` equals the row count, `out` is empty. A larger `K` gives `{"ok":false,"err":"bad offset"}`.
- **Error replies** for oversized lines use `{"ok":false,"err":"over 4096 bytes"}`. Invalid UTF-8 lines return `{"ok":false,"err":"invalid UTF-8 request"}`. An unknown command such as `?` returns `{"ok":false,"err":"expected c | safety | cost [--fn Name] | s | x Name [-b N] | complete FILE:LINE:COL [-b N] [--after K] | refs Name [--count] | impact Name [--tests] [--count] | ownership Name [--full] | find TERMS..."}`. Missing or ambiguous `impact` or `cost --fn` symbols return `{"ok":false,"err": str, "query"?: str}`.
- **Source errors** depend on which files the request needs. If qq can't read or parse a required source file, most queries return `{"ok":false,"errors":[...]}`. The `complete` request can still suggest members after a trailing `.` in unfinished code. Once the files parse, `s`, `x` and `refs` can answer even when type checking fails.
- **Fresh-process equivalence** means that each decoded reply MUST match a fresh `qq` invocation, even after an edit. For `complete`, send the same request to a new `qq serve` process. For other queries, remove the wrappers above and compare the exact CLI text for `s` and `x` and decoded JSON values for structured queries. `bench/query_session.py` checks edits that preserve modification times, symlink swaps, manifest edits and added or removed peer modules.

To see which errors a callback can return, try the [callback version of the typed error example](#typed-error-payloads-evolving) with a compiler built from this checkout. Move the first line of `offset.qq` into `faults.qq` and put `import faults: Read` in its place. Run `qq serve offset.qq` and send `s`. If the reply shows `Read` where `qq s offset.qq` expands it, run `qq s --layout --json offset.qq` in your shell to check the program and see the tags. The parameter `f` of `recover` has type `Fn() uint!bad(uint)|eof`.

## Editor Refactoring (`Evolving`)

`qq lsp` advertises `prepareRename` and `rename` when the client supports `workspace.workspaceEdit.documentChanges`. A rename returns a `WorkspaceEdit` with `documentChanges`. Each open document carries its current signed 32-bit version. Closed files carry `null`. Positions and ranges use UTF-16 code units. The server returns edits without writing files. Application and version conflict checks depend on the client.

Plans use unsaved open buffers, recheck affected roots and verify that the renamed declaration retains the same reference bindings. Workspace discovery visits local `.qq` files beneath `workspaceFolders`, falling back to `rootUri`, the manifest source directory or the active file's directory. It does not follow directory symlinks. Limits are 4,096 source files, 4,096 directories, depth 128, 1 MiB per source and 8 MiB of source in total. Unreadable or unparseable candidates reject the operation.

Rename rejects captures, conflicting snapshots, unchecked bindings, dependency edits and changes requiring coordinated structural interface or generic member updates. It also rejects changes to the `main` entry point, automatic `close` cleanup, implicit `next` iteration and implicit extern linker names. Reflection strings and other string-based name lookups remain unchanged. These limits can reject a valid manual rename.

Invalid positions return JSON-RPC error `-32602`. A rename that cannot be validated returns `-32803`. Clients without versioned edit support receive `-32601` for rename requests. The regression suite is `bench/lsp_session.py`.

## Diagnostic Code Permanence (`Stable v0.7+`)

A code keeps its meaning. When qq retires a diagnostic, it reserves the code. New diagnostics get unused numbers.

If you see `E130`, run `qq explain E130` for help with the borrow. You can look up any code below, even offline. To preview available fixes for a file, run `qq c --fix --dry-run --json main.qq`.

| Code | What it means |
| --- | --- |
| `E001` | Check the command, input, file access or indentation. Tabs and spaces can’t mix in one indent. |
| `E002` | A number overflows, a float or base prefix is malformed, or a dedent misses the outer indentation levels. |
| `E003` | A string or f-string needs a closing quote or an escape. |
| `E004` | A character literal is invalid, non-ASCII or missing its closing quote. |
| `E006` | Unexpected character. |
| `E007` | Invalid escape sequence. |
| `E010` | Missing expression or delimiter, or invalid interpolation in an f-string. |
| `E011` | The parser expected a name or another token. |
| `E012` | Unexpected token at the top level. |
| `E013` | Invalid test declaration. |
| `E014` | Invalid parameter list or a default in an `extern` or `iface` declaration. |
| `E015` | Invalid array length expression. |
| `E016` | Missing indented block. |
| `E017` | More than one statement in an unbraced inline body, or an extra colon before a braced block. |
| `E018` | Check the struct shorthand, an empty `{}` in an f-string or an `else` guard that doesn’t exit. |
| `E019` | Invalid interface method declaration. |
| `E020` | A nesting or specialisation limit was reached. The parser allows 512 levels. Generic specialisation allows 64 levels, 16,384 instances in total and 4,096 bytes per mangled name in the compiler’s internal encoding. |
| `E100` | A semantic check failed without a more specific code. |
| `E101` | Unknown effect. |
| `E102` | Unknown type. |
| `E104` | Undeclared error tag. The compiler can suggest an edit. |
| `E105` | Undeclared effect, denied dependency capability or forbidden write to a foreign or container field. This also covers a mock guard reachable from a public function or production entry point. Missing `mem` has no automatic edit. |
| `E106` | Compound assignment to an undeclared variable. |
| `E107` | Unknown enum variant or invalid pattern. The report can include `suggest`. |
| `E108` | Unknown name, duplicate field in a struct literal, nonconstant default or required parameter after a default. The report can include `suggest`. |
| `E109` | Unknown field or method. The report can include `suggest`. |
| `E110` | The value can’t be called or the target of `with` is invalid. |
| `E111` | Wrong number of arguments. |
| `E112` | A call can fail and the caller leaves the error unhandled. The compiler can suggest an edit. |
| `E113` | Another file’s private `_` name or another package’s `pkg` name is out of scope. |
| `E114` | A write, move or conversion would break a read-only restriction. Replacing a file-private `sync.Atomic` global or taking its address also gives this code. |
| `E115` | Unknown or excess field in a literal. The report can include `suggest` for an explicit field name. |
| `E116` | Type, range, sign, return, cleanup or inference mismatch, or an incomplete enum match. |
| `E117` | A type or stack frame exceeds 1 GiB, or a type contains itself by value. |
| `E118` | A name is declared twice or a wildcard import makes it ambiguous. |
| `E119` | `break` or `continue` has no enclosing loop body. In a condition, bound, iterable or filter, it targets the nearest outer loop. |
| `E120` | Two error tags have the same FNV-1a hash. |
| `E121` | Unknown or repeated named argument. |
| `E122` | A borrow may outlive a local, temporary or arena. Check calls that can retain a view, escaping scoped `Fn` values and borrowed captures in owned closures. |
| `E123` | Use after move or close, double close, partial field cleanup or an ambiguous close with several owners. |
| `E124` | Invalid constant declaration or a nonconstant argument to `asm_u32`. |
| `E130` | A write, move or close invalidated a view, iterator or pointer. The report can include the `mutation` and `binding` locations. |
| `E131` | `--warn-leaks` or `qq safety` warns about a discarded owner or a field or view taken from a temporary. Bind the owner first. |
| `E132` | Borrows in a call or expression can overlap and at least one allows writes. |
| `E133` | A non-null `*T`, `iface` or `fn` needs an initialiser, or a type can’t start at zero. If `Map.entry` reports this, supply a value with `Map.get_or_put` or `Map.set`. |
| `E134` | A thread transfer requires `Send` or a shared read requires `Sync`. A worker or its cleanup can’t use `state`. |
| `E135` | An operation is unavailable with `--freestanding`. |
| `E136` | The compiler can’t prove the stack fits within `--stack-limit <bytes>`, or the program exceeds the limit. |

## CLI Preset Permanence (`Stable v0.7+`)

Single-letter presets are permanent aliases that forward all additional flags (including `--json`, `-k`, `-b`, `--fix`, `--warn-leaks`) and file arguments identically to their long expansions:

| Preset | Permanent Expansion | Purpose |
| --- | --- | --- |
| `qq c` | `qq check --compact` | Fast compact type, effect, and ownership check |
| `qq t` | `qq test --fail-only` | Run inline `test` blocks in requested root files |
| `qq d` | `qq test --diff --fail-only` | Differential test across compiled backend and interpreter |
| `qq s` | `qq sigs --no-deps --lines` | Parse-only public/private signatures with line numbers unless `--layout` requests checking |
| `qq m` | `qq map --summary` | Module dependency and declaration count summary |
| `qq x` | `qq context --dense` | Symbol definition, callees, and references (`-b N` text byte cap or `--json`) |
| `qq v` | `qq verify --brief` | Static obligation proof summary (`bounds`, `div0`, contracts) |

With `--json`, `qq t` and `qq d` report counts for all selected tests. They list only failures in `cases` and omit the field when nothing failed.

From the repository root, run `qq t -t interp --json -k split examples/frames.qq`. You get `{"total":1,"passed":1,"failed":0}`. Replace `split` with `no-match` and all three counts drop to zero. Both commands exit successfully.

Use `qq test --json` to see every case. Check `skipped` before `ok`. A skipped case has `"ok":false` in `--json` and `"ok":true` in the legacy `qqc test --jsonl` stream. Both mark it with `"skipped":true` and leave it out of `failed`.

## Reserved vs Contextual Keywords (`Stable v0.7+`)

- **Reserved keywords** cannot be used as names. The 30 reserved words are `as`, `break`, `catch`, `const`, `continue`, `defer`, `elif`, `else`, `enum`, `extern`, `fail`, `false`, `fn`, `for`, `if`, `iface`, `import`, `in`, `match`, `mut`, `none`, `pub`, `return`, `struct`, `test`, `true`, `trust`, `type`, `uses` and `while`.
- **Contextual keywords** can be used as names outside the constructs below.
  - `packed` is a keyword just before `struct` on the same line. You can write `packed struct Header: tag byte, size u32` and still name a variable `packed`.
  - `req` and `ens` mark preconditions and postconditions on function or extern headers or at the start of the body. `inv` marks loop invariants on `while` and `for`. You can also use all three as variable, parameter, struct field, enum payload, function, and method names.
  - `use` introduces a scoped binding in `use x = expr` and exposes parameter fields in `f(use p Point)`. In a parameter list, `use S` still names a parameter `S` of default type `uint`. Write `use: Point` for a parameter named `use`.
  - `pkg` marks package visibility before a top-level declaration or a struct field. It remains an ordinary identifier elsewhere, including `pkg(...)`, `pkg.method(...)` and typed constants named `pkg`. Use `mmio` as an effect name in a `uses` list.
  - `with` opens a field scope in `with p` and standalone `with(p)`. Use `v = with(p)` for a call. Tight `with[i]` indexes the variable. Put a space before an array literal to open a scope, as in `with [p][0]`.
  - `move` introduces an owned closure before a parameter list and a body. Use `move || { ... }` or a colon followed by an inline or indented body. A `move` closure can take a scoped `Fn` parameter. Passing a `move` closure where a scoped `Fn` is required is rejected. Parenthesized `in` lists allow adjacent items, so `x in (1+move || { 2 }())` still has two items, `1+move` and `|| { 2 }()`. To use an owned closure there, parenthesize the closure itself, as in `x in ((move || { 2 })())`.
  - `arena` is a keyword immediately after `trust` in `trust arena { ... }` or `trust arena: stmt`. Elsewhere it is a normal identifier.
  - `max=` and `min=` are compound assignment operators when whitespace separates them from a preceding lvalue (`x max= y`). `max` and `min` remain normal identifiers everywhere else.
  - `ret` names the return value inside `ens` postconditions. Elsewhere it is a normal identifier.
  - `self` — implicit `*Type` receiver inside `Type.method(...)` bodies.
- **Keyword addition rule:** New language constructs MUST prefer contextual keywords or existing syntax before reserving any new global identifier.

## Reproducible Build Contract (`Stable v0.7+`)

The [bootstrap script](selfhost/bootstrap.sh) uses the qq compiler written in Rust (`target/release/qqc`, Stage 0) and Clang to build Stage 1. Stage 1 emits Stage 2 directly. Stage 2 compiles the same source with the same target and flags to produce Stage 3. Matching SHA-256 digests for Stage 2 and Stage 3 establish a fixed point for that build.

For Diverse Double-Compiling, Stage 2 also builds a compiler through C11 and Clang. That compiler must emit the same direct executable. The script compares generated C11 and WebAssembly separately.

When installed, the compiler built with Clang is `bin/qq`. The direct Stage 3 compiler is `bin/qq-x64` on x86-64 Linux or `bin/qq-a64` on ARM64 Linux and Apple silicon macOS.

With those binaries and the Stage 0 compiler in place, run `python3 bench/repro_check.py --strict` from the repository root. Add `--skip-selfhost` to skip recompiling the compiler for `c11`, `aarch64` and `wasm32`. The [reproducibility checks](bench/repro_check.py) compare the following outputs.

- The two installed compilers must produce byte-identical output for the same input and target. The comparisons cover `aarch64`, `aarch64-linux`, `aarch64-raw`, `x86_64-linux`, `x86_64-windows`, `x86_64-raw`, `riscv64-linux`, `riscv64-raw`, `riscv32-raw`, `wasm32`, `wasm32-wasi` and `c11`.
- The script varies working directories, output names and time settings. It checks `native` at `-O0`, `-O2` and `-O3` and compares C11 builds with absolute paths and with relative paths in separate tests.
- When comparing C11 output with `-g` or `--profile`, use the same relative source path in each directory. An absolute path can change the generated `#line` directives.
- The Windows executable must have a zero `TimeDateStamp`. The script checks both installed compilers for `/Users/` and `/tmp/` in the output of `strings`.
- Repeated runs in different directories must give identical results for the test cases covering `qq check --json`, `qq test --json`, `qq check --fix --dry-run --json`, `qq x ... -b N`, `qq doc`, `qq verify --smt-dir` and the `qq.lock` file written by `qq sync`.

## Language & Standard Library Evolution Policy

- **Pre-1.0 (`0.x.y`, current):** `bin/qq`, Stage 0 `qqc`, and `std/` are versioned and pinned as a single unit. Additive JSON fields, new `std/` modules/functions, and new diagnostic codes may ship in any patch or minor release. Any breaking change to a `Stable v0.7+` machine protocol requires a minor version bump (`0.x+1.0`), a documented migration path, and simultaneous updates to both compilers and the verification suite in `bench/`.
- **Post-1.0 (`1.x.y`, planned):** Semantic versioning applies to the language syntax, `std/` public APIs, CLI flags, and machine JSON schemas. Deprecating any `Stable` CLI flag, JSON key, or `std/` signature requires at least two minor releases with deprecation warnings before removal. Protocol framing or breaking wire changes to `qq serve` or `--json` envelopes will require explicit version negotiation before activation.
