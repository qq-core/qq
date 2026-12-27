# Getting started

The four readings are 18, 21, 20 and 17 degrees. Two reached 20. One exceeded it. Let's write the first count and make sure we can tell the difference.

## Run one file

[Install qq](https://qq-lang.com/install/) and run `qq --version` in a terminal. In an empty directory, save this as `main.qq`.

```qq run playground
main() uses io:
 readings=[18,21,20,17]
 count=0
 for n in readings:
  if n>=20: count++
 print_u(count)
```

*Listing 1.1a. Counting readings at or above 20*

```sh
qq check main.qq
qq run main.qq
```

`qq check` checks the program without running it. `qq run` prints `2`. Change `>=` to `>` and run it again. Both versions pass the checker. Only one counts the reading of 20.

Execution starts in `main`. The `uses io` on its first line accounts for the call to `print_u`. The loop visits each reading in order. The indentation puts `print_u` outside the loop, so you get one total.

## Let the compiler catch a missing effect

Let's make a different mistake. Put this short version in `main.qq` and run `qq check main.qq`.

```qq expect-error: E105
main(): print_u(2)
```

*Listing 1.1b. Printing without declaring the effect*

```text
main.qq:1:1: error[E105]: function 'main' performs undeclared effect(s): io
main.qq:1:9: note: calling builtin 'print_u' requires io
```

Read the two locations together. The first points to the function whose declaration needs work. The second points to the call that needs permission to write output. The numbers after the filename give the line and column, starting at one.

Add `uses io` to the declaration and check it again.

```qq check
main() uses io: print_u(2)
```

*Listing 1.1c. Declaring the output effect*

That fixes the declaration. We still need a way to catch the mistake in the comparison.

## Put the rule in a test

Replace the file with this version. Now the function that counts readings doesn't need to print anything.

```qq test
at_least(readings const []uint,limit uint) uint:
 count=0
 for n in readings if n>=limit: count++
 count

main() uses io:
 readings=[18,21,20,17]
 print_u(at_least(readings,20))

test "count the reading on the limit":
 readings=[19,20,21]
 assert(at_least(readings,20)==2)
 assert(at_least(readings[..0],20)==0)
```

*Listing 1.1d. Testing both the boundary and the empty input*

`at_least` takes a read-only slice of unsigned integers and a limit. The `uint` after the closing parenthesis is the result type. The last expression, `count`, supplies that result. The `if` on the loop keeps just the readings we want.

The test puts a reading on either side of the limit and one exactly on it. The second call uses an empty slice of the same array. It checks that the count starts at zero even when the loop body never runs.

```sh
qq test main.qq
qq run main.qq
qq build --release -o count main.qq
```

Try the `>` edit again. `qq test` now points you to a failing test. Restore `>=` and rerun it before building. The release command writes an executable. On Linux or macOS, run `./count` to see the same `2`.

## Give the program a home

Run these commands from the directory containing `main.qq`.

```sh
qq init readings
cd readings
qq test
```

`qq init` creates a small working program with its own test. Open `qq.toml` and look at the two paths.

```toml
name = "readings"
version = "0.1.0"
entry = "src/main.qq"
src = "src"
```

Replace `src/main.qq` with the tested counter above. From inside `readings`, run the commands without a filename.

```sh
qq check
qq test
qq run
qq build --release -o count
```

`entry` gives the compiler a starting file. `qq test` also looks for tests under `src`. With an explicit filename, it selects tests in that file. That's handy when a project has grown to several modules and you're changing just one.

## Summary

Use `qq check` for the rules the compiler knows, `qq test` for the rules you specify and `qq run` to see what the program does. Use `qq build --release` when you want to keep the executable.

We passed an array into `at_least` without copying its elements. Next you'll see [how a slice makes that work](syntax-and-types.md).
