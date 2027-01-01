# qq-hash

This workload walks a directory tree, streams each regular file through SHA-256 and IEEE CRC-32, sorts the relative paths and writes a binary manifest with an HMAC-SHA-256 tag. It compares 20,000 small files and eight 128 MiB files. The large case reads 1 GiB without buffering whole file contents. All programs keep the file paths in memory.

qq writes the manifest to a temporary file in batches. With one worker, it writes records as it reads the files. With several workers, qq shares a buffer for up to 32,768 results. It adds each group to the manifest in path order, then reuses the buffer. The other programs build the whole manifest in memory before writing it.

Each executable accepts `ROOT OUT WORKERS MODE`. `MODE` is either `--no-fsync` or `--durable`. Both modes use the same executable for each language and produce byte-identical manifests. A symlink supplied as `OUT` is atomically replaced as a directory entry, leaving its referent unchanged. A symlink supplied as `ROOT` is rejected, including when the path has trailing slashes. A directory root can have trailing slashes. `OUT` must name a file. A trailing slash, a final `.` or `..`, or a missing or non-directory parent makes publication fail. Durable mode flushes the staged file before its atomic rename, then flushes the containing directory. The measurement includes process startup, traversal, reads, hashing, output and exit.

The timed fixtures use shallow directory trees with no symbolic links in the paths to `ROOT` or the output directory. On Linux, qq-hash rejects symbolic links in those path components. It also rejects entries more than 128 levels below `ROOT`. The Go and C implementations accept some paths outside this range. The measured results cover the generated fixtures.

The manifest starts with `QHASH001` and a little-endian file count. Each sorted record contains the relative path, file size, SHA-256 digest and CRC-32. A final HMAC-SHA-256 tag uses the public benchmark key. `fixtures.py` computes an independent streaming reference and checks every output byte.

qq uses `std/crypto` and `std/bytes`. Go, Zig and Blood use their standard libraries. C calls OpenSSL 3 for SHA-256 and HMAC and uses zlib for CRC-32. Rust forbids unsafe application code and uses `sha2`, `hmac`, `crc32fast`, Rayon and `rustix`. Its dependencies are locked in the benchmark's own Cargo workspace. These implementation differences are recorded with the build commands and tool versions.

## Run

Use Linux x86-64 with Clang, OpenSSL 3, zlib, Go, Rust 2024 and Cargo, Zig 0.17, Blood 0.0.22 and Python's `tiktoken` package installed. The qq row uses this checkout’s compiler and standard library. The runner builds it with `qq build --release bench/apps/hash/hash.qq -o "$work/bin/qq"`. On Linux x86-64 this selects the default `native` target and `-O3` with runtime checks enabled. The runner fetches the locked Rust dependencies before measuring the release build.

```sh
work=$(mktemp -d)
python3 -B bench/apps/hash/run.py prepare "$work"
python3 -B bench/apps/hash/run.py measure "$work" small --workers 1 --cpus 28
python3 -B bench/apps/hash/run.py measure "$work" large --workers 2 --cpus 28,29
python3 -B bench/apps/hash/run.py report "$work"
```

Run `python3 -B bench/apps/hash/test_report.py` to check report validation and publication without building the benchmark.

Preparation builds each executable once and runs edge, small-file, 1 GiB, both-mode, invalid-mode and path controls. The latter check symlink and hard-link replacement, raw parent traversal and trailing slashes on roots and outputs. It records compiler versions and digests, stripped and unstripped sizes, source digests, loaded shared-library digests and `o200k_base` token counts.

For qq, `test_o200k` counts the top-level `test` blocks. Helpers outside those blocks, including the reader used by the cancellation test, count toward `prod_o200k`. Both counts exclude manifests and the shared Python checks.

By default the runner measures seven executables in two modes over 14 rounds. Use a multiple of 14 for `--rounds` with this set. In each block of 14 rounds, the Williams schedule puts every combination of executable and mode in each position once. Across the block, each combination immediately follows every other one once, counting only runs in the same round.

The runner pins each process to the requested CPUs and verifies the manifest after every timed run. It records the exact binaries and reference digest. For each mode the report shows the median time and interquartile range in milliseconds, plus two memory readings in KiB.

- `wait4` reports the peak resident set size for each timed run. The table shows the largest of these values.
- `VmHWM` shows the highest value observed in `/proc` during a separate warmup. Sampling can miss the final peak. Only the `edge` fixture allows a missing reading, shown as `n/a`.

The runner rejects a result if any timed peak or warmup reading reaches 64 MiB.

The reference pass and one warmup per executable and mode aim to leave the input in the page cache. The runner does not measure residency, so these runs do not establish cold-storage throughput. The `--durable` time includes file and directory sync calls. Results are specific to the filesystem, device cache policy and measurement host. A successful sync call does not model sudden power loss or prove the storage device's cache behaviour.

Each result has a SHA-256 receipt binding its exact JSON bytes to the prepared host, CPU affinity, compiler and binaries. The reporter opens result paths without following symlinks and rejects fixture content, permission or timestamp changes. Publication errors trigger rollback to the previous pair. If rollback also fails, the writer reports it and leaves any unrestored backup in place. A process crash between the two renames can leave a mismatched pair, which the reporter rejects. Receipts live beside the results and are not signed, so they cannot authenticate against a user who edits both files.

The qq application has no root `trust`, `uses mem` or extern calls. Its file and crypto libraries may use internal trusted primitives. Source, build and executable digests belong to the prepared work directory, so rerun `prepare` after changing the app or compiler.
