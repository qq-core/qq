# flexgrep

flexgrep is a small recursive text search tool built in `qq`. It prints matching lines with their path, line number and column, and it offers literal and regex search, ASCII-only case folding, per-file counts and matching-file output.

Binary files containing a NUL byte are skipped. Files larger than 16 MiB are skipped by default, and `--max-bytes` sets another limit. Recursive walks skip symlinks. A symlink supplied as a root is reported as an error.

## Build and run

```sh
qq test examples/flexgrep/main.qq
mkdir -p target
qq build --release -o target/flexgrep examples/flexgrep/main.qq
./target/flexgrep needle examples
./target/flexgrep --regex '^main\(' examples/latency
./target/flexgrep -i --count --max-bytes 65536 needle examples/flexgrep std/str.qq
qq run -t wasm32 examples/flexgrep/main.qq -- --count alpha examples
```

`-i` and `--ignore-case` use ASCII-only case folding for literal and regex searches. `--files-with-matches` prints only matching paths. A no-match search exits with status 1, matching common command-line search tools.

The `wasm32` artifact imports qq host functions. `qq run -t wasm32` supplies the Node.js host integration. The raw artifact does not run directly with the `wasmtime` CLI.

## Benchmark

Build `target/flexgrep` as above and put `rg` on your `PATH`. Run `python3 examples/flexgrep/bench.py --runs 12` to compare per-file counts for the literal `needle` across 64 generated text files (262,144 lines).

Both programs search with one worker and a 16 MiB file limit. The runner uses `rg --no-config --no-ignore --hidden --no-unicode -j1` for the ASCII input. The expected counts include a hidden file, a file named in an ignore rule and a file with zero matches. Both programs skip a binary file and an oversized file.

The runner checks counts, regex matches and matching paths before timing. It alternates which program goes first and checks every timed count. The medians include process startup and file reads with a warm filesystem cache. Compilation happens separately. Use `--runs 1` for a quick check without a timing report.

This example leaves out ripgrep’s ignore rules, glob filters, multiline matching and parallel directory scans.
