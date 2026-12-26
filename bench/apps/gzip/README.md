# qq-gzip

Compression reads files in 65,535-byte chunks. It writes one gzip member and keeps a rolling 32 KiB history across dynamic DEFLATE blocks. The separate one-shot API uses fixed-Huffman blocks for inputs larger than 65,535 bytes. The compression level defaults to 6 and accepts 1, 6 or 9. The app rejects output paths that alias the input and publishes through an atomic sibling file.

Compress with `qq run bench/apps/gzip/main.qq -- INPUT OUTPUT.gz [LEVEL]`. Extract with `qq run bench/apps/gzip/main.qq -- -d INPUT.gz OUTPUT [MAX_BYTES]`. Extraction buffers the compressed input and decoded output in memory, and publishes only after successful decoding. The optional byte limit bounds decoded output. Verify a stream without writing it with `qq run bench/apps/gzip/main.qq -- -t INPUT|- [MAX_BYTES]`.

## Check and measure

Run `python3 -B bench/apps/gzip/test_cli.py --qq-bin /path/to/qq` to check alias rejection, compression levels, atomic extraction and stream verification. The benchmark runner builds the app with the default `qq build --release` configuration before timing. It checks decoded output length and SHA-256 and requires one complete gzip member.

Run `taskset -c 28-29 python3 -B bench/apps/gzip/run.py --size-mib 200 --profile mixed --level 6 --runs 3 --qq-bin /path/to/qq` for a pinned smoke check. It verifies every output and prints round timings, but no comparison medians. Omit `--runs` for the default balanced comparison, which covers at least nine rounds. Repeat for both profiles, `mixed` and `history`, at levels 1, 6 and 9. The runner itself does not set CPU affinity. See the [pilot results](PILOT.md) for archived measurements and corpus digests.
