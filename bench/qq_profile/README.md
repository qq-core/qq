# Native QQ profiles

Find hot functions, stacks and instruction offsets in a release build. Capture runs locally on macOS with Python 3.9 or later, the Xcode command line tools and a self-hosted QQ compiler. Read saved captures on any host with Python.

## Capture once

The example profiles the compiler checking its own sources. Run from the repository root.

```sh
out=$(mktemp -d)
python3 -B bench/qq_profile/run.py --save "$out/qq.json" selfhost/src/main.qq check --no-cache selfhost/src/main.qq
```

All profiler flags precede the entry file. Remaining arguments go to the program. The default compiler is `bin/qq`. Use `--qq PATH` or `QQ_BIN` to select another compiler and `QQ_STD` for its standard library.

The profiler runs the target once. The program can have side effects and still finish before the sampler attaches. A capture failure never triggers another run. The child inherits the current directory, standard input and standard error. The profiler measures the byte count and SHA-256 digest of stdout in a temporary file.

`--interval-ms` defaults to 1. `--seconds` defaults to 10 and limits sampling. The target runs to completion. The native executable uses `-t native --release -O3` and contains no added counters. Profiling affects execution, so measure speed separately.

## Inspect offline

```sh
python3 -B bench/qq_profile/run.py --report "$out/qq.json" --top 4 --json
python3 -B bench/qq_profile/run.py --report "$out/qq.json" --focus lex.qq --folded "$out/lexer.folded"
```

Use `--json` for ranked data and `--save` for the full `qq.profile.v1` capture. Reports contain build identities and may contain local paths. Replay reads only the named capture. No recorded path is opened. `--save` and `--folded` require new files. The [QQ flame graph](../../examples/flamegraph/main.qq) reads caller-first folded stacks.

## Read the numbers

- Self counts a sample only at its leaf. Inclusive counts it once per distinct function on its stack, even in recursion. The denominator includes all recorded thread samples, including waits, startup, outside libraries and missing stacks. Missing frames can hide intermediate calls.
- `--focus TEXT` selects stacks by symbol, function name or source path. Descendants show where work ends inside the selection. Shared bodies have one identity. `possible_shared_samples` counts additional ambiguous matches separately.
- `sites` ranks exact leaf PCs. `image_offset` is a byte offset from the loaded image base. `symbol_offset` starts at the native symbol. Some rows combine several PCs. `grouped_samples` keeps the total without assigning individual weights.
- The child reports elapsed time including startup, user and system CPU time, and peak RSS. Check `run.stdout_sha256` for equivalent output. Use `build.artifact_sha256` to identify a specific binary when inspecting offsets.
- Sampling verifies the PID and executable name. Some captures begin before the loader exposes its image list. The report flags that case with `sample_uuid_verified=false`. Check warnings and source coverage before drawing conclusions.

The profiler compares compiler and source receipts for the native build and two generated C files. The optimized and debug C declarations must agree. Source locations indicate the captured function declaration. Optimizations can attribute inline work to its caller, combine functions or split off cold paths. Unresolved symbols retain their weight. C11 receipts can have `backend_verified=false` even with matching artifact hashes.

Run the portable regression suite with `python3 -B bench/test_qq_profile.py`.
