# Count visits with SQLite

This app counts visits by name in a local database. It uses the [SQLite binding](../sqlite/README.md) as a local path dependency. The [app manifest](qq.toml) declares the dependency and the capabilities it grants to the binding.

Install Clang, `pkg-config` and SQLite's development files. Run these commands from this directory in a Unix shell. `qq sync` caches the local dependency, and the app writes `visits.sqlite` in the temporary directory.

```sh
work=$(mktemp -d)
qq sync
qq build -t native -o "$work/visits" src/main.qq
(cd "$work" && ./visits Ada)
(cd "$work" && ./visits Ada)
```

The first run prints `1` and the second prints `2`. The app binds the name as a parameter and reads the updated count in the same transaction as the write.

Use `transaction_query` to run a read-only query after the writes and get owned rows when the commit succeeds. Use `transaction_integer` when the result should be one row with one `INTEGER` column. If the result has a different shape or storage class, `transaction_integer` returns `bad_result` and rolls back the writes.

Both functions take an optional SQLite lock wait in milliseconds. The default `0` disables waiting. The app asks for `1000`. SQLite can stop waiting early, so handle errors even when you set a timeout.
