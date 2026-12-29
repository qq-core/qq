## ai.txt / Standard library

- For JSON Lines (NDJSON), import `std/json_pull`. For each line from `str.lines(s)`, set `p=json_pull.pull(line)` and read one value. Inside an object or array, read one value per key or element. To skip a value, check that `p.skip_val()` succeeds. Exhaust each container and check `p.finish()` to reject incomplete or trailing input.
- In a POSIX executable, import `std/signal` and check `signal.install()` before blocking on a `net.Poller`. After `n=p.wait(-1)?`, check `p.interrupted()` even if sockets are ready. Stop waiting on shutdown. The wake descriptor stays readable after `signal.take()`. The interpreter does not report OS signals. Windows console events have no wake descriptor.
