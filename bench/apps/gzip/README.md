# qq-gzip

Compression reads files in 65,535-byte chunks and writes one gzip member with a rolling 32 KiB history. The level defaults to 6 and accepts 1, 6 or 9. The app rejects an output path that resolves to the input path and publishes through an atomic sibling file.

Compress with `qq run bench/apps/gzip/main.qq -- INPUT OUTPUT.gz [LEVEL]`. Extract with `qq run bench/apps/gzip/main.qq -- -d INPUT.gz OUTPUT [MAX_BYTES]`. Extraction reads concatenated members and streams the decoded bytes to a temporary file. It publishes the file after all members pass verification. The optional byte limit applies to the total decoded output. Verify a stream without writing it with `qq run bench/apps/gzip/main.qq -- -t INPUT|- [MAX_BYTES]`.

On Linux, qq-gzip follows symbolic links in the destination directory path. If `out` points to `project/runs`, writing `out/../archive.gz` creates `project/archive.gz`. The same rule applies when you extract a file. If the output file itself is a symbolic link, qq-gzip refuses to replace it. The comparison uses ordinary files and directories without symbolic links.

## Check and measure

Run `python3 -B bench/apps/gzip/test_cli.py --qq-bin /path/to/qq` to check alias rejection, compression levels, atomic extraction and stream verification. The benchmark runner builds the app with the default `qq build --release` configuration before timing. It checks decoded output length and SHA-256 and requires one complete gzip member.

Run `taskset -c 28-29 python3 -B bench/apps/gzip/run.py --size-mib 200 --profile mixed --level 6 --runs 3 --qq-bin /path/to/qq` for a pinned smoke check. It verifies every output and prints round timings, but no comparison medians. Omit `--runs` for the default balanced comparison, which covers at least nine rounds. Repeat for `mixed` and `history` at levels 1, 6 and 9. Add `--decode` to compare extraction from the same GNU gzip stream. The runner itself does not set CPU affinity. See the [pilot results](PILOT.md) for archived measurements and corpus digests.

### Add the reference wrappers

To include flate2, build the [Rust wrapper](rust/Cargo.toml) with `cargo build --release --locked --manifest-path bench/apps/gzip/rust/Cargo.toml`. Pass its `gzip-flate2` executable with `--flate2-rust-bin PATH`.

To use zlib-ng in place of the Python codecs, build the [C wrapper](zlib_ng.c) against zlib-ng configured with `ZLIB_COMPAT=OFF`. Pass the executable with `--zlib-ng-native-bin PATH`. You can use both flags together for compression or with `--decode` for extraction. With both flags, the default comparison runs twelve rounds across qq, GNU gzip, zlib-ng and flate2.
