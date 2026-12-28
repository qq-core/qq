# Getting started

Imagine you're checking a thermometer. It sent you four readings, 18, 21, 20 and 17 degrees. How many reached 20 degrees?

If you said two, you counted the reading right on the limit. Let's write a program that makes the same decision. Then we'll see how a test can tell us if we change that decision by mistake.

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

The first command checks your program without running it. The second prints `2`.

Let's walk through Listing 1.1a with those four readings.

1. `readings` holds the four numbers in order. We start `count` at zero.
2. The loop gives the name `n` to each reading in turn. The first reading, 18, is below the limit, so the count stays at zero.
3. Both 21 and 20 make `n>=20` true. Each time, `count++` adds one. The last reading, 17, leaves the count at two.

Execution starts in `main`. Notice where `print_u` lines up with `for`. It runs once after the loop, so you get one total. The `uses io` on the first line accounts for writing that total to the terminal.

Now change `>=` to `>` and run both commands again. The program still passes the check. It prints `1`. How could the compiler know which comparison we meant?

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

```qq run playground
main() uses io: print_u(2)
```

*Listing 1.1c. Declaring the output effect*

Run `qq run main.qq`. You'll see `2` again. We've fixed the declaration. Now let's give qq a way to catch the mistake in our comparison.

## Put the rule in a test

Replace the file with this version. Now the function that counts readings doesn't need to print anything.

```qq test
/// Count readings at or above the limit.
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

We haven't created a project yet, so include `main.qq` in each command.

```sh
qq test main.qq
qq run main.qq
qq build --release -o count main.qq
```

Look for `PASS` beside the test's name. Now change `>=` to `>` in `at_least` and run `qq test main.qq` again. You'll see `FAIL`. We have two assertions in that test. Which one failed?

Run `qq test -t interp main.qq` to ask the interpreter. If you copied Listing 1.1d as written, you'll see `assert failed at main.qq:13`. That's the first assertion. We expected two readings, but only 21 is greater than 20.

What about the empty slice? Leave `>` in place, swap the two `assert` lines and run `qq test -t interp main.qq` again. Now the same assertion fails on line 14. That tells us the check for an empty slice passed.

Put the assertions back in their original order, restore `>=` and run the three commands above again. The test passes. The last command writes an executable. On Linux or macOS, run `./count` to see the same `2`.

### Read your function's documentation

Suppose someone wants to call `at_least`. How can they tell whether a reading of exactly 20 counts without reading the loop?

```sh
qq doc --no-deps main.qq
```

The `--no-deps` flag leaves out imported modules. Find `at_least` in the output. Under its signature you'll see “Count readings at or above the limit.” The three slashes above the function attach that sentence to its declaration.

Change `///` to `//` and run the command again. The signature stays, but the sentence disappears. An ordinary comment is just for someone reading the source.

Restore the third slash. Now a caller can read the rule with `qq doc` and you can check it with `qq test`.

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

## Rules

- Use `qq check` to ask whether the program is valid.
- Put a rule the compiler can't infer in a `test`. Include a value right on the boundary.
- Use `qq run` to try the program and `qq build --release` to keep the executable.

## Summary

You wrote a function, made a test fail and used it to check your fix. Along the way, you passed both a whole array and an empty part of it to the same function. Next we'll see [how slices make that possible](syntax-and-types.md).
