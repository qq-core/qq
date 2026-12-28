# The qq Manifesto

qq is a systems programming language for coding agents and the people who review their code. We want the path from an idea to tested native code to take less time and fewer tokens.

## What you can use today

- `qq check` checks types, ownership and effects. Owned values are cleaned up when they go out of scope. You can write borrowed views without lifetime annotations, and the language runs without a garbage collector.
- Release builds retain bounds checks unless the compiler proves them redundant or you pass `--unchecked`. Raw memory, foreign calls and `trust` blocks need review. An application can grant specific permissions to dependencies in `qq.toml`.
- `qq safety --json` reports trust sites and proof results. Review unresolved and assumed obligations in a passing report. `qq build --verify-output` checks machine code or WebAssembly module structure on [supported targets](SPEC.md#verifying-output). The project has had no formal third-party security audit of the compiler or standard library.
- `qq fmt` formats source, `qq view` lets you read it in Python, JavaScript or Go style, and `qq doc` looks up an API from your checkout. The [stability policy](STABILITY.md#surface-classification-matrix) names the interfaces with a compatibility commitment. See the [target notes](SPEC.md#compilers--targets) for current platform and runtime coverage.

## What we’re working towards

### Less work to reach tested code

When agents and people make the same mistake twice, look for a clearer diagnostic, a better library operation or a simpler rule. Measure retries, time and model tokens as well as the final source. Keep the code readable without the tools that helped write it.

### Stronger checks and a smaller base to review

Keep ownership checking practical without lifetime parameters. Prove more about bounds, aliases and concurrency. Keep raw memory and foreign interfaces small enough to review, and say which checks run and what they cover.

### Faster builds and programs

Aim to match or beat Rust and C on real workloads with release checks enabled. Measure end-to-end time, peak memory and binary size. Keep optimisations that help more than one workload.

### Predictable behaviour across targets

Work towards the same results in the interpreter and on supported native and WebAssembly targets. Build on reproducible toolchains and compatibility tests. Make crashes and profiles useful in optimised builds.

## How we make trade-offs

1. Keep runtime checks unless a proof makes them redundant. When code must be trusted, put as little as possible behind that boundary.
2. Remove compiler shortcuts that only recognise a benchmark pattern. Use one canonical `qq build --release` result in each performance comparison. Publish the measured source, build settings and acceptance checks, and state the limits of each result.
3. Improve inference, APIs and diagnostics before adding syntax. Make each new feature earn its place in a working program.
4. Share compiler logic where possible and remove the old path when its replacement is ready.
