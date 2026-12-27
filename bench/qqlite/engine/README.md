# Native qqlite page codec

This experimental QQ package reads and builds SQLite format 3 table and index B-trees.
It handles overflow chains, freelists and auto-vacuum pointer maps. Records stay opaque.
The codec checks page ownership and structural bounds. Checking SQL values, collation
order and schema semantics remains the caller's responsibility.

Run these from the repository root with a local QQ build and Python's sqlite3 module.

```sh
bin/qq test --no-cache --diff --strict-borrows --fail-only bench/qqlite/engine/*.qq
python3 -B bench/test_qqlite_pages.py --qq bin/qq
```

On an ARM64 host with direct code generation, repeat the Python command with `--target aarch64`.
The harness creates 27 temporary databases across three page sizes, three text encodings and
three auto-vacuum modes. SQLite checks the schema, headers, table and indexed reads, integrity
and a subsequent write. Each case also rejects an input shortened by one byte.

`repack.qq` is a test driver for the fixture's three known roots in order, the catalog, one rowid
table and its secondary index. It reads a closed rollback-mode database from standard input
and emits a fresh image on standard output. Use only the temporary test fixtures. It does
not discover roots, preserve free space, coordinate locks or recover journals and WAL files.
The driver caps input at 16 MiB. The codec caps images at 1 GiB before SQLite's lock-byte page.
