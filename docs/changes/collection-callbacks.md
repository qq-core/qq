## ai.txt / Expressions and control flow

> - After `:` write one statement or indent a block by one space. A branch or closure body can use braces. Use `if true:` to give a local owner a shorter scope. The last expression returns its value. `defer cleanup()` runs at scope exit.
- After `:` write one statement or indent a block by one space. Branches and closures can use braces. In a braced closure, use `if ok { ... }` for a branch and `for i..n { ... }` for a loop. Use `if true:` to give a local owner a shorter scope. The last expression returns its value. `defer cleanup()` runs at scope exit.

## ai.txt / Standard library

> - `bytes.reader(s)` reads bounded views without `mem`. `json.obj_iter` and `json.arr_iter` return raw views. Check `it.ok()` after exhaustion. `csv.writer` streams fields and `csv.Reader.next_row` reuses a row. Use `owned_set.new()` for owned string keys and `html.push_escaped(&buf,s)` to append escaped text.
- `bytes.reader(s)` reads bounded views without `mem`. `json.obj_iter` and `json.arr_iter` return raw views. Check `it.ok()` after exhaustion. `csv.writer` streams fields and `csv.Reader.next_row` reuses a row. Use `html.push_escaped(&buf,s)` to append escaped text.
> - In a POSIX executable, import `std/signal` and check `signal.install()` before blocking on a `net.Poller`. After `n=p.wait(-1)?`, check `p.interrupted()` even if sockets are ready. Stop waiting on shutdown. The wake descriptor stays readable after `signal.take()`. The interpreter does not report OS signals. Windows console events have no wake descriptor.
- `p=net.poller()` creates a `net.Poller`. In a POSIX executable, import `std/signal` and check `signal.install()` before waiting. After `n=p.wait(-1)?`, check `p.interrupted()` even if sockets are ready. Stop waiting on shutdown. The wake descriptor stays readable after `signal.take()`. The interpreter does not report OS signals. Windows console events have no wake descriptor.
- For a set that owns its string keys, import `std/owned_set` and start with `s=owned_set.new()`. `s.add(k)` copies a new key and returns `false` for a duplicate. `s.has(k)` checks membership.
- To sort by reference, call `v.sort_by(cmp)` on a `Vec<T>` or `sort.sort_by_ref(xs,cmp)` on a slice. `cmp(a,b)` takes two `const *T` arguments and returns an `int`. Return a negative value to put `a` first, zero for a tie or a positive value to put `b` first.
