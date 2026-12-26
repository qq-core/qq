# The qq Manifesto

`qq` is a systems programming language built from first principles to be the best language for coding agents and a fast, clear language for humans.

Most systems languages inherit decades of compromises: lifetime annotation soup, verbose error ceremony, slow edit-compile loops, opaque build scripts, and sprawling compiler monoliths. `qq` challenges those defaults directly. Every design choice aims at one outcome: **the shortest, cleanest path from intent to verified, memory-safe, native code that beats or matches Rust and C.**

## What we build toward

### 1. Best for agents, clear for humans
- Optimize for high signal per token, low retry rates, and first-try compiles.
- Keep code equally clear and debuggable for humans: one file per module, zero-import defaults, canonical formatting (`qq fmt`), focused multi-span diagnostics (with `--compact` and `--json` for tools), runnable doc tests, and deterministic reading views (`qq view --style python|js|go`).
- Continuously improve syntax ergonomics, type and borrow inference, ownership exchange primitives, concise stdlib helpers, and CLI discovery (`qq doc`, `qq find`, `qq guide`, `qq safety`). Clean methods and sharper inference are core strengths, not bloat.

### 2. World-class memory safety without lifetimes or GC
- Deterministic RAII with no garbage collector and no `'a` lifetime parameters.
- Fail-closed static borrow analysis, relational bounds and overflow proofs, static concurrency checks, a minimal audited unsafe micro-core, and machine-code verification (`--verify-output`).
- Explicit effects (`uses io`, `uses alloc`, `uses mem`, `uses state`, `uses sync`), declarative `[link]` C FFI with no arbitrary compile-time build scripts, and default-deny unsafe capabilities in external dependencies unless explicitly allowlisted in `qq.toml`.

### 3. Faster than Rust and C through real optimization
- Target peak end-to-end runtime speed, tiny binaries, low peak RSS, and sub-second edit-compile loops through real compiler engineering: unified SSA MIR, proof-driven check elision, strong register allocation, and cache-friendly algorithms.
- Hill-climb continuously on fresh, realistic workloads. Profile where cycles, allocations, binary bytes, and compile time actually go, keep general wins, and revert complexity that does not earn its keep.

### 4. Enterprise reliability and cross-platform parity
- Identical semantics across `interp`, C11, `x86_64`, `aarch64`, `riscv64`, `wasm32`, macOS, Linux, Windows, and freestanding embedded targets.
- First-class release crash context, native stack unwinding, and optimized profiling without dropping to `-O0`.
- Strict `STABILITY.md` tiers so `Stable` APIs never break silently, backed by automated signature checks, compatibility tests, and clear release migration notes.

### 5. Honest measurement — no benchmaxxing, no hype
- Report one canonical `qq build --release` result matching what users run out of the box, with displayed source pinned byte-for-byte to the measured binary.
- Never add benchmark-specific compiler shortcuts, never disable safety to win a chart, and never cram unreadable lines to game token or line counts.
- State plainly what is proven today, what is in progress, and what is not yet claimed.

### 6. DRY, YAGNI, and low tech debt
- **DRY:** Keep one source of truth across the stack — one safety analyzer, one unified SSA MIR feeding every backend, one minimal unsafe core.
- **YAGNI:** Build what real software actually needs. Reject speculative syntax, macro daemons, and abstractions added "just in case".
- **Subtract before adding:** Delete superseded layers once their replacement lands. Keep modules readable and bounded (`<= 500` lines), zero external bootstrap crates, and bit-for-bit reproducible self-hosting.

## How we resolve trade-offs

1. **Safety never bends for speed.** Win with proofs and better codegen, never weaker checks.
2. **General optimizations beat benchmark tricks.** If an optimization only helps one benchmark pattern, remove it.
3. **Clean methods and sharper inference beat syntax ceremony.** Add new syntax only when inference or a stdlib primitive cannot solve the problem cleanly.
4. **DRY, YAGNI, and deletion beat tech debt.** Every new layer must earn its place and retire older code.
5. **Correctness and predictability outrank speculative features.** Solid foundations first.
