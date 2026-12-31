# The qq programming language

<div align="center">
  <img src=".github/qq-quokka.svg" alt="Cocoa the quokka" width="128">

[Website](https://qq-lang.com/) · [Install](https://qq-lang.com/install/) · [Documentation](https://qq-lang.com/docs/) · [Playground](https://qq-lang.com/play/) · [Contributing](CONTRIBUTING.md)
</div>

## Overview

qq is a general-purpose programming language for coding agents and the people who review their code. This repository contains the [compiler](selfhost/src/), [standard library](std/) and [examples](examples/).

The compiler checks types, ownership and effects. You can borrow data without lifetime annotations. Owned values are cleaned up when they go out of scope, without a garbage collector.

qq is experimental. Use the compiler and standard library from the same revision. See [what’s stable](STABILITY.md#surface-classification-matrix).

## Quick Example

Suppose a request is slow if it takes at least 20 milliseconds. Save this as `limit.qq`.

```qq
slow(ms uint) bool: ms>=20

test "at the limit":
 assert(slow(20))

main() uses io:
 if slow(25): puts("slow")
```

`slow` returns a Boolean. The test checks the exact limit. In `main`, `uses io` tells you the function can print output.

## Quick Start

[Install qq](https://qq-lang.com/install/) on Linux, macOS or Windows. Run these commands in the folder where you saved `limit.qq`.

```sh
qq check limit.qq
qq run -t interp limit.qq
qq test -t interp limit.qq
```

The program prints `slow` and the test passes. Change `>=` to `>` and run the commands again. The program still prints `slow` for 25 ms, but the test fails because `slow(20)` now returns `false`. Put the equals sign back to make the test pass.

`-t interp` uses the built-in interpreter. To build a native executable, run `qq build --release limit.qq`. The default build uses Clang on Linux and Windows.

## Building from Source

The main compiler is written in qq. The [bootstrap compiler](src/) is written in Rust.

To [build and test both compilers](CONTRIBUTING.md#build-and-test), install a Rust toolchain that supports the 2024 edition, Clang and Node.js.

<a name="how-fast-is-qq"></a>

## Benchmarks

We timed three programs on synthetic inputs. They summarise a million requests, combine 200,000 rows of stack samples and find the cheapest routes across a 768 × 512 map.

We used `qq build --release` with qq 0.8.24. All four languages produced identical output for each task.

| Language | Requests (ms) | Stacks (ms) | Terrain (ms) | Source tokens |
| --- | ---: | ---: | ---: | ---: |
| qq | 52.49 | 21.50 | 4.42 | 968 |
| Rust | 69.25 | 24.55 | 5.11 | 1,680 |
| Go | 125.75 | 21.27 | 5.36 | 1,478 |
| Python | 506.69 | 125.49 | 86.92 | 864 |

Times are medians of 12 runs after one warmup on an AMD EPYC 4545P (Linux x86-64, CPU 14). They include startup, file I/O and exit.

The request report sorts latency samples. qq used a radix hybrid. Rust used `sort_unstable`, Go used `slices.Sort` and Python used `list.sort`.

We counted source tokens across all three programs with `o200k_base`, excluding tests and libraries. We used `qq fmt --pretty` for qq and the checked-in formatting for the other languages.

[Method and reproduction steps](bench/apps/README.md) · [Raw samples](https://qq-lang.com/results.json) · [More benchmarks](https://qq-lang.com/benchmarks/)

### Coding agent effort

We asked coding agents to [build 15 applications](bench/agent_cost/friction.md#building-15-applications). The qq solutions used fewer source tokens than the Rust solutions on 11 tasks and fewer than the Go solutions on 11. Rust and Go each took fewer build turns than qq on all 15.

The agents generated 19.8% more output tokens on average in qq than in Rust. We ran each setup once per task. These figures use the qq 0.8.20 sessions that started with the project documentation.

## Tooling & Editors

- `qq fmt limit.qq` prints the formatted source.
- `qq lint limit.qq` checks for unreachable functions and trailing whitespace.
- `qq doc std/html.Tag.attr` explains how to tell a missing HTML attribute from an empty one.

The compiler includes a language server, `qq lsp`. [Set up your editor](editors/README.md) for VS Code, Cursor, Windsurf, Zed, Neovim or Sublime Text.

## Documentation & Contributing

- Start with the [language guide](https://qq-lang.com/guide/) or [extract links from HTML](https://qq-lang.com/tour/).
- Look up [language rules](SPEC.md), [build targets](SPEC.md#compilers--targets) and [standard library functions](https://qq-lang.com/library/).
- Give your coding agent [llms.txt](llms.txt) and the [qq skill](skills/qq/SKILL.md). Run `qq guide std` to look up library signatures.
- Read the [project goals](MANIFESTO.md). The [contributing guide](CONTRIBUTING.md) shows where to find the code and how to run the tests.
- [Report security concerns privately](.github/SECURITY.md).

## License

Copyright 2026 The qq contributors. Licensed under the [Apache License, Version 2.0](LICENSE).
