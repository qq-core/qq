# Profile a qq program

Where does the time go when you read eight million rows? On x86-64 or ARM64 Linux, `qq profile` builds a static release executable, runs it once and shows where it spent CPU time.

## Save a run

Try the [stack counter](../apps/stacks/) from the repository root. The input repeats one stack so the program does plenty of work and prints one row.

```sh
out=$(mktemp -d)
awk 'BEGIN { while (++i<=8000000) print "app 1" }' > "$out/input"
src=bench/apps/stacks/stacks.qq
qq profile --save "$out/before.json" "$src" -- "$out/input"
```

Put program arguments after `--`. A program can change files even if it finishes too quickly to collect a sample. The profiler never retries it.

`--save` writes the full `qq.profile.v1` capture. Add `--json` to print a ranked report. Use a new path for each capture and each folded file.

The profiler records a byte count and SHA-256 digest for stdout. The compiler forwards stderr after the run. The built-in recorder accepts up to 16 MiB per stream.

## Inspect offline

```sh
qq profile --report "$out/before.json" --focus stacks.qq --top 5 --json
qq profile --report "$out/before.json" --folded "$out/stacks.folded"
```

Paste `stacks.folded` into the [flame graph](https://qq-lang.com/flame/). Each line lists callers first and ends with the sample count. Use `--focus` to export a smaller slice.

Replay reads only the named capture. It works without the program or its sources. Recorded paths can be local to the build machine. Check them before sharing the file.

- **Self** counts samples that end in the function. **Inclusive** counts each stack containing it once, even for a recursive call.
- `--focus TEXT` matches a function, symbol or source path. Percentages still use all samples. Descendants show where work ends inside the selection.
- **Callers** count each focused stack's weight once at the caller of its first match. Add `--callers-in TEXT` to choose the nearest matching ancestor in the full stack. JSON ranks `callers` by `focus_samples` and reports `unattributed_caller_samples` when no eligible ancestor was captured. `--top` can omit lower-ranked callers.
- `sites` ranks leaf instructions. `image_offset` counts bytes from the image base and `symbol_offset` from the function start. Check `build.artifact_sha256` before using offsets.
- The run includes wall time, user and system CPU time, and peak resident memory. Linux peak RSS is approximate. Small runs can report zero or include memory from the launcher.

The built-in sampler uses a 1 ms process CPU timer, frame pointers and DWARF line tables. It needs no external profiler. Signals can merge or reach another thread.

Stacks stop at 128 frames. Some worker frames can be missing. Inlined calls can appear in their caller. Unresolved samples keep their weight.

## Compare two runs

Change the program or repeat the same run to see how much the samples move.

```sh
qq profile --save "$out/after.json" "$src" -- "$out/input"
qq profile --compare "$out/before.json" "$out/after.json" --json
```

Each delta is after minus before. `delta_pp` measures the change in share of all samples in percentage points. `run.max_rss_bytes.delta` is in bytes.

Check source coverage before interpreting hotspot changes. `source_samples` counts samples with any mapped QQ frame. `source_leaf_samples` counts those ending in a mapped QQ frame. A QQ caller in a runtime copy contributes only to the first count. Both include the whole capture even with `--focus` or `--top`.

The profiler checks the target, machine, recorder, settings and stdout length and digest. It rejects a mismatch. Check other results, such as files written, separately.

One pair has `"variance": null`. Repeat the workload on ordinary release builds to measure speed. Profiling changes execution.

## Count allocation requests

```sh
qq profile --allocations --save "$out/requests.json" "$src" -- "$out/input"
qq profile --allocations --save "$out/second.json" "$src" -- "$out/input"
qq profile --compare "$out/requests.json" "$out/second.json" --json
```

This separate build counts emitted function entries and direct allocation and reallocation requests. Inlined work counts toward the caller. Regular builds have no counters.

`requested_bytes` adds each requested size. It excludes allocator overhead and internal runtime work. Peak RSS covers the process. Request counts have no sampled stacks.

## Other recorders

The Python 3.9+ driver uses the same capture format. Put flags before the source and program arguments immediately after it. Set `--qq PATH` or `QQ_BIN` to override `bin/qq`.

On Apple Silicon macOS, the Python driver can sample a direct ARM64 profiling build:

```sh
python3 -B bench/qq_profile/run.py --direct --qq bin/qq --save "$out/direct.json" "$src" -- "$out/input"
```

`--direct` uses function symbols without QQ source-line mapping. The direct profiling build adds symbols and frame pointers, so use ordinary release builds to measure speed. Both the Python driver and built-in `qq profile --report` and `--compare` can replay direct captures.

```sh
python3 -B bench/qq_profile/run.py --report "$out/direct.json" --top 20
```

Python `--compare` can compare captures from the same direct binary. When the binaries differ, it groups symbol-only frames whose identity cannot be verified. Use ordinary release builds to measure speed changes.

On macOS, `image_uuid` identifies the executable. If the sampler omitted its image list, ordinary reports show `"sample_uuid_verified":false`. Comparisons show this flag for `before` and `after`. To require a match for each executable during capture, replay or comparison, add `--require-sample-uuid`.

```sh
python3 -B bench/qq_profile/run.py --report run.json --require-sample-uuid --json
```

An unverified sample exits 1 before writing saved or folded output. With `--json` the driver writes `{"error":"missing_sample_uuid","input":"report"}` to stderr. The input can also be `capture`, `before` or `after`. Replay checks the recorded flag and cannot authenticate an edited file.

```sh
python3 -B bench/qq_profile/run.py --save "$out/other.json" "$src" "$out/input"
python3 -B bench/qq_profile/run.py --report "$out/other.json" --top 4 --json
qq profile --report "$out/other.json" --top 4
```

- Linux x86-64 and ARM64 use `perf_event_open` and the direct `--profile` build. This needs pidfd support, `addr2line` and permission to sample user CPU time.
- macOS uses `sample` and Xcode command line tools. The default `-t native --release -O3` route maps two C11 builds to source declarations. On Apple Silicon, Python `--direct` uses a verified `-t aarch64 --profile -O3` build and Mach-O function symbols. Thread samples include waits.
- `--allocations` uses Clang to build a separate C11 executable with counters. Compare it with another capture made by the same recorder.
- The Python driver's `--events` also times calls in a separate C11 build. It adds up elapsed time across calls and threads, including waits and time off CPU. `self_ns` excludes time in instrumented callees. `inclusive_ns` includes it. Overlapping calls can make totals exceed the program's elapsed time.

The Python driver also supports `--live` for a separate C11 build. It follows requests to malloc, calloc and realloc through free and resize.

```sh
python3 -B bench/qq_profile/run.py --live --save "$out/heap.json" "$src" "$out/input"
python3 -B bench/qq_profile/run.py --report "$out/heap.json" --top 4 --json
```

The heap summary covers tracked requests across the whole run, including when a focus filter is applied. A successful resize transfers the full request to the resizing function. A failed nonzero resize leaves the previous request in place. The profiler rejects incomplete captures including a null result when resizing an existing block to zero. Compare two live captures with the Python driver for global heap deltas and changes in allocation requests by function. Function peaks may occur at different times and cannot be summed.

The tracker records allocations after the allocator returns and removes entries before freeing. Concurrent peaks reflect lock order. Library internals, allocator rounding and tracker storage are excluded. `tracker_capacity_bytes` describes the final block table, excluding temporary growth buffers and function counters. `null_results` includes null results for zero-byte requests. `unmatched_releases` counts pointers released without a matching recorded allocation. An unobserved release can leave a tracked entry at exit even when that count is zero. Investigate retained bytes separately before diagnosing a leak.

The Python sampler defaults to `--interval-ms 1 --seconds 10`. The program runs to completion even if sampling ends earlier. Check the warnings for missing frames or partial runs.

Shared code can have several names. `possible_shared_samples` reports ambiguous matches. `grouped_samples` counts samples grouped across several instruction offsets.

For offline `--report` and `--compare`, the Python driver leaves stdout empty on failure. Comparison validates both captures and checks that profile settings, including allocation instrumentation, match before comparing stdout. After argument checks, `--json` failures exit 1 with one JSON object on stderr. A difference in stdout size or digest gives `"error":"output_mismatch"`. Other runtime errors give `"error":"profile_failed"`. Both include a human-readable `message`. The sampler UUID check keeps its separate `missing_sample_uuid` diagnostic. Usage errors still exit 2 with help text.
