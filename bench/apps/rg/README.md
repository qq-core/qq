# qq-rg

Each program walks a directory tree in parallel, opens the files, searches their contents and writes the number of matching lines per file. The runner checks every result against an independent Python byte search. It times the walk, pattern compilation, reads, matching and output together.

## Run

Start in the repository root on Linux x86-64 with the self-hosted compiler, Python 3.11+, Clang and GNU strip. The runner builds the search program with `qq build --release` and runs the shared controls.

```sh
python3 -B bench/apps/rg/run.py check
```

Add `--vs-rg` to `check` to include installed ripgrep in the controls. Use `--qq /path/to/qq` on `check` or `prepare` to select the compiler. Both use this checkout's `std/`.

### Compare qq and ripgrep

For timings, also install ripgrep, static glibc, util-linux and Node.js with `js-tiktoken`. Set `QQ_TIKTOKEN_PATH` to the installed package directory if needed. By default, the runner times qq and installed ripgrep in both tiers.

Choose an empty work directory with a few GiB free. Preparation downloads the [Linux 6.12 source archive](https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.12.tar.xz) and checks its SHA-256 before extracting regular files. Use `--archive /path/to/linux-6.12.tar.xz` for a local copy.

```sh
work=$(mktemp -d)
python3 -B bench/apps/rg/run.py prepare "$work"
python3 -B bench/apps/rg/run.py measure "$work" --cpus 0,2,4,6
python3 -B bench/apps/rg/run.py report "$work"
```

Choose one logical CPU per physical core with `lscpu -e=CPU,CORE`. Each invocation gets the listed CPUs and the same worker count. The driver pins the Python output reader to the same cores, so buffering and pipe traffic can affect the result. Use a separate work directory for a different thread count. Measurement can take tens of minutes. To split it up, select `--tier byte` or `--tier repo`, `--query literal`, `--query regex`, `--query rare` or `--query decl`, and `--cache cold` or `--cache warm`. For example, `--tier byte --query literal --cache cold --batch 8` adds up to eight rounds. Repeat the command to resume. A final unfiltered run fills any gaps. Run one driver at a time in the work directory.

### Include local reference programs

To add C, Rust, Go, Zig and Blood to the byte tier, install LLD, PCRE2 with its 8-bit development header and JIT, Rust 2024 with Cargo, Go, Zig and Blood. Use `--pcre2-header /path/to/pcre2.h` for a nonstandard include path. Cargo and Blood resolve locked dependencies before timing builds. The seven-program pilot used Clang 18, Rust 1.100.1, Go 1.22.2, Zig 0.17.1, Blood 0.0.22 and ripgrep 16.0.0.

```sh
work_local=$(mktemp -d)
python3 -B bench/apps/rg/run.py prepare "$work_local" --local-references
```

Use the same `measure` and `report` commands with `$work_local`. The report labels the byte tier diagnostic because the local implementations use different regex prefilters. The repository tier still compares qq and installed ripgrep.

## Workload

The tree contains C, C++, Rust, assembly, Python, Go, device tree and reStructuredText files. The projection excludes hidden paths, links, NUL bytes, UTF-8 BOMs and line breaks in paths. The two ignore files and an empty `.git` directory come from the fixture. The table gives source bytes before filesystem rounding.

| Tier | Files | Bytes | Programs |
| --- | ---: | ---: | --- |
| Byte | 70,551 | 1,404,213,583 | qq and ripgrep with `--no-ignore --no-unicode --encoding=none`. With `--local-references`, also C, Rust, Go, Zig and Blood. |
| Repository | 62,251 | 1,310,700,888 | qq with `repo` and standard ripgrep with Unicode and local ignore files enabled |

The repository tier excludes `tools/`, `drivers/net/wireless/` and `*.dts` outside `arch/arm64/`. The Python oracle applies these path conditions directly. The qq program reads nested `.gitignore` files and applies ordered glob, directory, root-relative and negation rules. This covers the fixture's rules. It doesn't implement all of Git's ignore semantics. Ripgrep ignores parent and global rules so local machine settings can't change the input.

| Query | Mode | Pattern | Matching lines in byte / repository mode |
| --- | --- | --- | ---: |
| Literal | fixed | `spin_lock` | 44,734 / 41,928 |
| Regex | regex | `EXPORT_SYMBOL(_GPL)?\([A-Za-z_][A-Za-z0-9_]*\)` | 36,441 / 34,589 |
| Rare | fixed | `start_kernel(void)` | 14 / 14 |
| Declaration | regex | `^[ \t]*(struct\|union\|enum)[ \t]+[A-Za-z_][A-Za-z0-9_]*[ \t]*\{` | 120,545 / 106,140 |

The timed patterns use shared ASCII semantics. A separate untimed query checks that every nonempty file contributes its expected line count. Go's regexp package decodes UTF-8. Rust uses byte regexes, C and Zig use PCRE2, Blood uses its regex package with Unicode disabled, and qq uses `std/regex`. The repository comparison exercises default ripgrep features on these patterns. It doesn't test general Unicode regex equivalence.

## Contract

From the search root, pass `WORKERS fixed PATTERN` or `WORKERS regex PATTERN` to each local executable. The worker count is 1 through 64. The pattern must be nonempty and contain no LF. Only qq accepts an optional fourth argument, `repo`. The runner invokes upstream ripgrep with its native command line.

Both modes skip symbolic links. Byte mode skips dotfiles and hidden directories. Repository mode skips them by default. For example, `!.allow-dir/` in the root `.gitignore` lets you search `.allow-dir/main.c` in a Git repository. The file `.allow-dir/.hidden` still needs its own exception.

Count lines containing at least one match. LF ends a line, CR stays in the line, and an unterminated final line counts. Write `./path`, NUL, the positive decimal count and LF for each matching file. Paths can contain line breaks. The driver rejects duplicates and compares sorted records outside the timed region. Each application returns success on an empty result. The runner handles ripgrep's exit code 1 for that case.

Suppose a file starts with a UTF-8 byte order mark followed by `spin_lock`. In repository mode, qq and ripgrep skip one leading mark, so `^spin_lock` matches. Byte mode keeps the mark, so the pattern misses.

In repository mode, qq uses a UTF-16 byte order mark to tell little-endian and big-endian text apart. It replaces malformed sequences with U+FFFD and skips one leading U+FEFF in the decoded text before checking for NUL. Byte mode searches the original bytes.

All six local programs skip the whole file if the search input contains a NUL. The controls include a NUL after a matching line and a full block. Ripgrep can report matches before discovering a late NUL, so its controls use an early NUL. The timed trees contain only text.

A repeated group on a long line checks that the C and Zig programs retry with the PCRE2 interpreter when they exhaust its JIT stack. Other checks cover block splits, optional prefixes, blank lines, raw bytes, nested ignore rules, links, wide directories and malformed arguments.

Each qq worker keeps a stack of directories. An idle worker can take a directory from another worker or share the list of entries returned by `fs.list_dir`. Each worker reuses a 64 KiB `File.read_into` buffer and carries unfinished lines across reads. A required literal lets qq skip lines that cannot match. The regex engine checks candidate lines. For an unanchored pattern using the bitmask matcher, matching can start at a required prefix within the line. The applications differ in directory traversal, buffering and library choices. Treat the results as end-to-end search times.

## Measurements

Each block has 14 rounds per query and cache state in each tier. In the two-program comparisons, qq and ripgrep take turns going first. With local references, the byte tier uses seven rotations of a Williams design and their reversals. Each program occupies every position equally often and follows each other program equally often within rounds. Use `--blocks 2` for 28 rounds.

The static launcher visits the private corpus before every sample. For cold runs it requests `POSIX_FADV_DONTNEED` for each file. For warm runs it reads any file with missing pages. It calls `mincore` as it prepares each file. The aggregate across those observations must have at most 1% resident for cold runs and at least 99% for warm runs. Directory metadata stays warm. Storage-controller caches and the machine-wide page cache aren't flushed.

A monotonic clock measures fork through process exit. `wait4` supplies per-process peak RSS, involuntary context switches and input blocks. Zero RSS readings are unavailable. The report shows the maximum observed RSS and the number of usable readings. Times use the median and the difference between the inclusive 75th and 25th percentiles.

`prepared.json` records compiler versions, flags, source and executable digests, build times, sizes, token counts, safety counts and the qq build receipt. The runner rebuilds the qq program with a receipt outside the timer and compares the executable hashes before and after stripping. Build times exclude dependency downloads and stripping. Executable sizes exclude shared libraries such as PCRE2. Zig includes header translation, Blood runs a package check first, and upstream ripgrep is the installed executable. `runs/` holds individual samples. In `summary.json`, `comparisons` identifies the program set for each tier and `results` holds the timings. The runner verifies sources, binaries, file paths, contents and expected outputs before and after measurement. The digest includes empty directories.

`prod_o200k` counts production source, including comments. For qq, the runner puts top-level `test` blocks in `test_o200k`. That includes the worker cancellation test in `search.qq`. `qq_pretty_prod_o200k` measures production source after `qq fmt --pretty`.

`shared_fixture_o200k` covers `fixtures.py` and `checks.py`, which supply the inputs, reference results and shared checks. The counts exclude manifests, libraries and the timing driver.
