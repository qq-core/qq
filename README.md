<img src=".github/qq-quokka.svg" alt="qq" width="128"><br><sub>Cocoa the quokka.</sub>

---

qq is a general-purpose programming language for coding agents. The goal is to get to tested code in less time, with fewer tokens.

Start with the [qq guide](https://qq-lang.com/guide/) or browse the [documentation](https://qq-lang.com/docs/). The [qq Manifesto](MANIFESTO.md) explains the design goals behind the language.

A one-liner gets expensive if your agent has to write it three times. If a loop compiles until you move it into a helper, [show us both versions](bench/agent_cost/friction.md#priorities-for-new-reports).

Give your agent [llms.txt](llms.txt), [skills/qq/SKILL.md](skills/qq/SKILL.md) and `qq guide std` together. Then ask it to try one real task from your project and see where it gets stuck.

## Pull links out of HTML

```qq
main() uses io alloc:
 page=html.parse("<a href='/docs'>read <b>the docs</b></a>")
 pos=0
 text=Buf{}
 while page.next(&pos) as tag:
  if !str.eq_ignore_ascii(tag.name,"a"): continue
  href=tag.attr("href") else continue
  label=page.text(&pos,tag.name,&text)
  puts(f"{label} -> {href}")
```

Save this as `links.qq` and run `qq run -t interp links.qq`. It prints `read the docs -> /docs`. The URL borrows the original HTML. One buffer collects the text across nested tags.

`qq check links.qq` [checks ownership, borrows and effects](https://qq-lang.com/guide/#ownership-and-effects) without running the program. You don’t need a garbage collector or lifetime annotations.

To print the first grapheme cluster of each label, replace the `puts` line with `show_first(label,href)?` and add this function below `main`.

```qq
show_first(label str,href str) uses io alloc:
 i=0
 first=unicode.next_grapheme(label,&i)? else return
 puts(f"{first} -> {href}")
```

The `?` passes on a UTF-8 error. The `else return` skips an empty label. If the label starts with `👩🏾‍🚀`, all 15 bytes stay together.

[Walk through the example](https://qq-lang.com/tour/) or try the [full program](bench/links/links.qq). It reads a file or an HTTPS URL and writes links and form fields as JSON.

## How fast is qq?

We [timed three programs](https://qq-lang.com/benchmarks/) on synthetic inputs. One summarises a million requests, one combines 200,000 rows of stack samples and one finds the cheapest routes across a 768 × 512 map.

| Program | Requests (ms) | Stacks (ms) | Terrain (ms) | Tokens in all three |
| --- | ---: | ---: | ---: | ---: |
| qq | 55.82 | 27.66 | 5.59 | 891 |
| Rust | 96.18 | 29.93 | 6.36 | 1,187 |
| Go | 124.25 | 28.20 | 6.05 | 1,310 |
| Python | 547.61 | 147.44 | 83.82 | 844 |

We built each qq program with `qq build --release` using [qq 0.8.19](https://github.com/qq-core/qq/tree/7edf94e51828426922f9b30fe16fcd9cbfa070f1). The default Linux target used Clang `-O3` with bounds checks enabled. All four programs wrote identical output for each task.

Times are medians of 12 runs after one warmup on an Intel Core i9-14900K (Linux x86-64, CPU 13). They include startup, file I/O and exit. For the request report, qq sorted latencies with a radix hybrid. Rust used `sort_unstable`, Go used `slices.Sort` and Python used `list.sort`.

We counted production code with `o200k_base`, excluding tests and libraries. We used `qq fmt --pretty` for qq and the checked-in formatting for the others.

[Raw samples](https://qq-lang.com/results.json) · [Run the measured programs](https://github.com/qq-core/qq/blob/7edf94e51828426922f9b30fe16fcd9cbfa070f1/bench/apps/README.md)

### Coding agent effort

The [seven shared-task results](bench/agent_cost/RESULTS.md) count source and measure compile times and program runtimes. Across those tasks, qq used 1,352 source tokens without tests and 1,547 with tests. Python used 1,375. Those counts use `o200k_base`.

The [three earlier agent trials](https://qq-lang.com/benchmarks/#agents) used qq v0.8.17 and also recorded input and output tokens. The qq sessions starting with `ai.txt` took 140 build turns in total. Rust took 76, Go took 43 and Blood took 203. The three qq sessions starting with `SKILL.md` took 154 and are shown separately. There was one session per task and setup. The reports omit the model and effort settings, and the token counts alone cannot establish cost.

In the [15-application comparison](bench/agent_cost/friction.md#building-15-applications), qq used fewer production source tokens than Rust and Go on 11 tasks each. Rust and Go each took fewer build turns than qq on all 15. On 9 of 15 tasks, qq sessions produced more model output tokens than Rust sessions. The mean per task was 19.8% higher for qq (47,637 tokens against 39,769).

Each setup ran once per task. These figures use the qq sessions that started with the project documentation. The [per-task counts](bench/agent_cost/paired-application-records.csv) also give build turns for a second qq group that used the standalone guide. The records omit the model, effort setting, input tokens and elapsed time, so we can’t compare total cost or time to a working program.

### More benchmarks

The [qq-data benchmark](bench/apps/data/) streams seven million synthetic requests from CSV and NDJSON, then checks every output byte against a reference. Try it alongside [qq-http](bench/apps/http/) over loopback, [qq-rg](bench/apps/rg/) on a Linux source tree, [qq-gzip](bench/apps/gzip/) on a 200 MiB file or [qq-hash](bench/apps/hash/) across 1 GiB of file data.

On x86-64 or ARM64 Linux, `qq profile app.qq` shows where a run spends CPU time. [Save a run, draw a flame graph or compare two builds](bench/qq_profile/).

## Try it

[Try qq in your browser](https://qq-lang.com/play/) or [install qq](https://qq-lang.com/install/) on macOS, Linux or Windows. You get the compiler, standard library and language server together.

To [debug on Linux](docs/debugging.md), use `qq dap`. For F5 in VS Code, install the matching release VSIX or [build from source](editors/vscode/README.md#build-from-source).

If you already have Rust 2024 and Cargo, you can run the tests and the full example from the repository root. The bootstrap compiler has no external crates.

```sh
cargo run --bin qqc -- test -t interp bench/links/links.qq
cargo run --bin qqc -- run -t interp bench/links/links.qq -- bench/links/fixture.html
```

[Set up your editor](editors/README.md) for VS Code, Cursor, Windsurf, Zed, Neovim or Sublime Text. The `.vsix` includes qq file icons. Run `qq help dap` to check debugger support.

For a first edit, ask your agent to add a test for a link with no `href` and run it. `qq doc std/html.Tag.attr` explains how to tell a missing attribute from an empty one. For the whole module, run `qq doc --no-deps std/html`. Use `qq doc --compact std/http std/json` for short public API cards, `qq std http` for the full documented API or `qq find --all read` to search public names, signatures and docs by words. The [cheatsheet](ai.txt) fits in one file.

Run `qq check --compact --warn-leaks examples/logging.qq` to check types, effects and safety. Use `qq lint` to check selected files or the project entry for leaks, unreachable functions and whitespace problems. `--fix` repairs whitespace and final newlines after a clean recheck.

For something bigger, [find slow requests in a log](examples/latency/main.qq), [audit a site offline](examples/README.md#audit-a-site-offline) or [boot a RISC-V kernel](examples/kernel_rv32.qq).

The [compiler](selfhost/src/) is written in qq and [builds itself](selfhost/bootstrap.sh). It [targets](SPEC.md#compilers--targets) macOS (Apple Silicon), Linux (x86-64, ARM64, RISC-V) and Windows (x86-64). You can also build for the browser, WASI or bare metal.

Try cross-compiling from the repository root. Even on x86-64 Linux, `qq build --release -t aarch64-linux -o hello-arm64 examples/hello.qq` writes an ARM64 Linux executable directly. Use `-t native` to compile the generated C with Clang for your own machine. Use `qq build -t c11 examples/hello.qq` to save the C source in `a.c`.

qq is experimental. [See what’s stable](STABILITY.md#surface-classification-matrix) and pin the compiler and standard library to the same revision.

For compressed data, [`std/deflate`](std/deflate.qq) streams zlib and raw DEFLATE. [`std/zstd`](std/zstd.qq) reads and writes Zstandard frames in one call or as a stream.

[VS Code](editors/vscode/README.md) · [Tree-sitter](editors/tree-sitter-qq/) · [Language reference](SPEC.md) · [Build and test](CONTRIBUTING.md) · [Examples](examples/) · [Benchmarks](bench/README.md) · [Security](.github/SECURITY.md) · [Threat model](THREAT_MODEL.md)

Copyright 2026 The qq contributors. Licensed under the [Apache License, Version 2.0](LICENSE).
