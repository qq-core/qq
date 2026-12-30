# Shared-task source and runtime (`qq v0.8.23`)

Measured on `Linux x86_64`, `Intel(R) Core(TM) i9-14900K`, CPU `14` with `qq 0.8.23`, `Ubuntu clang version 18.1.3 (1ubuntu1)`, `rustc 1.100.1 (20ddd0171 2026-11-25)`, `go version go1.22.2 linux/amd64`, `Python 3.12.3`. Benchmark checkout HEAD is `725d317e15bfea853d9ecf19518989b6a415817e`. The qq binary SHA-256 is `b9f8fbf6972e892bc0d5e2e043ca8fc46b4dde9afe47122d7d0bf1c47f5565c7`. Tokenizer `js-tiktoken (o200k_base, cl100k_base)`. We timed 3 builds per compiled program. We timed 5 runs per program after 1 warm-up run.

Tables 1 and 2 count full `.qq` files and code excluding top-level `test` blocks. The benchmark uses `qq build --release` with the default target and optimisation settings. Each build writes a fresh binary. Compiler caches remain enabled where configured. Stdout must match byte for byte across runs and languages. The table trims surrounding whitespace for display.
All qq executables used `native`. Untimed build receipts match their artifact digests.

## 1. Source Token & Size Totals Across 7 Tasks

| Language | Total `o200k_base` | Total `cl100k_base` | Total Chars | Total LOC | `o200k` vs `qq` (code-only) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `qq` (code-only, excl. `test`) | 1,352 | 1,351 | 3,570 | 133 | baseline |
| `qq` (incl. `test`) | 1,547 | 1,546 | 4,091 | 161 | +14.4% |
| `Python 3` | 1,375 | 1,371 | 3,918 | 145 | +1.7% |
| `Rust` | 2,275 | 2,271 | 6,530 | 219 | +68.3% |
| `Go` | 1,785 | 1,786 | 4,825 | 252 | +32.0% |
| `C` | 3,200 | 3,194 | 9,292 | 319 | +136.7% |

## 2. Per-Task Token Counts (`o200k_base` / `cl100k_base`)

| Task | `qq` (code-only) | `qq` (incl. `test`) | `Python 3` | `Rust` | `Go` | `C` | Matched stdout |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `01_tot` | 113 / 113 | 151 / 151 | 128 / 128 | 162 / 162 | 143 / 145 | 183 / 183 | `7275997960` |
| `02_fib_dp` | 114 / 114 | 130 / 130 | 126 / 126 | 169 / 169 | 171 / 171 | 200 / 200 | `211325108` |
| `03_csv_sum` | 245 / 244 | 269 / 268 | 208 / 206 | 293 / 292 | 313 / 312 | 672 / 670 | `144000240000` |
| `04_kv_json` | 279 / 279 | 303 / 303 | 261 / 261 | 662 / 662 | 330 / 330 | 791 / 788 | `57600240000` |
| `05_crc32` | 85 / 85 | 108 / 108 | 60 / 58 | 237 / 237 | 100 / 98 | 296 / 296 | `1331417882` |
| `06_cli_filter` | 285 / 285 | 313 / 313 | 277 / 277 | 358 / 358 | 404 / 404 | 657 / 656 | `7502375000` |
| `07_ringbuf` | 231 / 231 | 273 / 273 | 315 / 315 | 394 / 391 | 324 / 326 | 401 / 401 | `1376490270136280511` |

### Formatting and inline tests (`o200k_base` / `cl100k_base`)

We count qq production code as written and after `qq fmt --pretty`. We count the original test blocks separately. Tokens can span block boundaries, so adding the two parts can give a different count from the whole file. All builds use the checked-in files.

| Task | Production as written | Production formatted | Tests only |
| --- | ---: | ---: | ---: |
| `01_tot` | 113 / 113 | 120 / 120 | 38 / 38 |
| `02_fib_dp` | 114 / 114 | 120 / 120 | 16 / 16 |
| `03_csv_sum` | 245 / 244 | 251 / 250 | 24 / 24 |
| `04_kv_json` | 279 / 279 | 288 / 288 | 24 / 24 |
| `05_crc32` | 85 / 85 | 91 / 91 | 23 / 23 |
| `06_cli_filter` | 285 / 285 | 293 / 293 | 28 / 28 |
| `07_ringbuf` | 231 / 231 | 247 / 247 | 42 / 42 |
| **Total** | 1,352 / 1,351 | 1,410 / 1,409 | 195 / 195 |

## 3. Compile Latency (Median ms)

| Task | `qq build --release` | `clang -O3` | `rustc -O` | `go build` |
| --- | ---: | ---: | ---: | ---: |
| `01_tot` | 66.8 | 50.6 | 56.8 | 102.3 |
| `02_fib_dp` | 74.5 | 58.4 | 62.5 | 103.9 |
| `03_csv_sum` | 166.9 | 61.2 | 99.4 | 101.2 |
| `04_kv_json` | 423.2 | 65.5 | 87.1 | 128.9 |
| `05_crc32` | 107.5 | 54.0 | 61.5 | 105.6 |
| `06_cli_filter` | 224.2 | 58.1 | 190.8 | 102.5 |
| `07_ringbuf` | 70.7 | 49.5 | 58.9 | 96.8 |
| **Median** | **107.5** | **58.1** | **62.5** | **102.5** |

## 4. Runtime Latency (Median ms, Includes Process Startup)

| Task | `qq build --release` | `clang -O3` | `rustc -O` | `go build` | `Python 3` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `01_tot` | 4.48 | 3.52 | 3.09 | 5.55 | 184.47 |
| `02_fib_dp` | 9.17 | 8.87 | 8.85 | 10.06 | 639.13 |
| `03_csv_sum` | 4.66 | 6.55 | 9.45 | 24.94 | 85.56 |
| `04_kv_json` | 7.42 | 15.78 | 11.89 | 224.04 | 351.03 |
| `05_crc32` | 0.46 | 9.00 | 8.95 | 1.75 | 10.57 |
| `06_cli_filter` | 2.36 | 1.75 | 3.52 | 2.68 | 24.97 |
| `07_ringbuf` | 1.38 | 1.03 | 1.32 | 4.18 | 232.07 |

## 5. Executable File Sizes as Built (Bytes)

These sizes include any symbols and debug sections left by the build. Shared libraries and external runtime files are outside these totals.

| Task | `qq build --release` | `clang -O3` | `rustc -O` | `go build` |
| --- | ---: | ---: | ---: | ---: |
| `01_tot` | 16,096 | 16,008 | 4,492,632 | 1,894,173 |
| `02_fib_dp` | 16,096 | 16,008 | 4,493,624 | 1,894,297 |
| `03_csv_sum` | 20,640 | 16,040 | 4,493,944 | 1,918,599 |
| `04_kv_json` | 24,896 | 16,040 | 4,493,960 | 2,425,104 |
| `05_crc32` | 24,504 | 16,040 | 4,494,040 | 1,905,483 |
| `06_cli_filter` | 20,688 | 16,240 | 4,501,752 | 1,916,681 |
| `07_ringbuf` | 16,520 | 16,064 | 4,492,856 | 1,898,414 |

### Stripped Copies (Bytes)

Scratch copies made with `llvm-strip --strip-all` (`llvm-strip, compatible with GNU strip Ubuntu LLVM version 18.1.3`). Each copy matched the timed executable's stdout byte for byte. These sizes still include any statically linked runtime code.

| Task | `qq build --release` | `clang -O3` | `rustc -O` | `go build` |
| --- | ---: | ---: | ---: | ---: |
| `01_tot` | 14,376 | 14,368 | 337,256 | 1,231,944 |
| `02_fib_dp` | 14,376 | 14,368 | 338,248 | 1,231,944 |
| `03_csv_sum` | 18,504 | 14,368 | 338,568 | 1,248,392 |
| `04_kv_json` | 22,600 | 14,368 | 338,584 | 1,594,920 |
| `05_crc32` | 22,576 | 14,368 | 338,664 | 1,240,168 |
| `06_cli_filter` | 18,512 | 14,400 | 344,960 | 1,248,392 |
| `07_ringbuf` | 14,408 | 14,376 | 337,480 | 1,236,040 |

## 6. Introductory `tot` Function Calibration

This table counts source text only. The five benchmark rows use the checked-in task programs. The `ilo` row uses its README sample for reference.

| Source | Characters | `o200k_base` | `cl100k_base` |
| --- | ---: | ---: | ---: |
| qq | 46 | 24 | 24 |
| Python | 92 | 36 | 36 |
| Rust | 89 | 43 | 43 |
| Go | 75 | 31 | 31 |
| C | 113 | 36 | 36 |
| ilo (README sample) | 36 | 20 | 20 |

## 7. `qq` Safety & Differential Verification Summary

| Task | `qq d` | `qq safety --json` `ok` | `root_unsafe_blocks` | `root_uses_mem` | `unsafe_blocks` (incl. `std/`) | `ownership_errors` | `possible_leaks` | `proved` |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `01_tot` | PASS | `true` | 0 | 0 | 0 | 0 | 0 | 2 |
| `02_fib_dp` | PASS | `true` | 0 | 0 | 0 | 0 | 0 | 1 |
| `03_csv_sum` | PASS | `true` | 0 | 0 | 70 | 0 | 0 | 194 |
| `04_kv_json` | PASS | `true` | 0 | 0 | 77 | 0 | 0 | 332 |
| `05_crc32` | PASS | `true` | 0 | 0 | 72 | 0 | 0 | 336 |
| `06_cli_filter` | PASS | `true` | 0 | 0 | 70 | 0 | 0 | 194 |
| `07_ringbuf` | PASS | `true` | 0 | 0 | 0 | 0 | 0 | 0 |

## 8. qq Summary

Across tasks, `qq build --release` median compile time was `107.5 ms` and median executable size as built was `20,640 B`.

The `04_kv_json` task uses `std/json` in qq, the Go and Python standard JSON decoders, and task-specific scanners in Rust and C that extract only `ok` and `cost` from this fixed fixture.

The `05_crc32` task uses bundled `std/bytes.crc32`. Rust and C update a 256-entry table one byte at a time, while Go and Python use their standard-library CRC-32 helpers.

For `06_cli_filter`, qq, Rust, Go and Python use their string search routines. C uses `memchr` and `memcmp` to find and check candidates.

qq source totaled `1,352` `o200k_base` tokens for code alone and `1,547` including tests.
