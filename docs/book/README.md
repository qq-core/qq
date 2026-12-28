# The qq Book

A thermometer sends four readings. Two of them reached 20 degrees. How would you write a program to count them? What should it do if a reading is missing?

We'll start with that little program. As we add to it, we'll have a reason to ask how qq represents a value, who can change it and how to tell the caller that something went wrong.

## Who this book is for

If you've written a function and a loop in another language, you have enough to get started. You can learn about pointers, borrowing and cleanup as we go. If you've used them before, try predicting what the compiler will say before you run an example.

[Install qq](https://qq-lang.com/install/) and open a terminal in an empty directory. You can also try some examples in the [playground](https://qq-lang.com/play/). Look for “Open in playground” under the code.

## How to use this book

If you're new to qq, [start with four readings](getting-started.md). You'll run a program, change one character to make a test fail and fix it. We'll come back to those four readings as we go.

- In [Syntax and types](syntax-and-types.md), you'll change two readings through a slice and see which values in the original array change.
- In [Structs, enums and interfaces](structs-enums-interfaces.md), we'll keep track of which sensor sent a reading and what happens when it goes offline.
- In [Optionals and errors](optionals-and-errors.md), you'll see why a reading of zero, an empty field and a bad number need different answers.
- In [Effects and capabilities](effects-and-capabilities.md), we'll test a sampling rule without relying on a random draw.
- In [Closures and modules](closures-and-modules.md), you'll give the same loop two different jobs and share it between packages.

### Where to go after Part I

Part II starts at a ferry terminal. You have a passenger's name in a buffer. Who frees it when you hand the ticket to the printer? [Ownership and cleanup](ownership-and-cleanup.md) follows the buffer. [Borrowing and views](borrowing-and-views.md) shows what changes when the printer just reads the name.

Why would a call on line 6 try to print the name after line 7 clears the buffer? In the [diagnostics walkthrough](diagnostics-walkthrough.md#e130-which-operation-came-last), you'll follow the compiler's notes back to the line that borrowed the name.

In Part III, we'll follow a request [from source to executable](compiler-pipeline.md). You can then [build the compiler itself](self-hosting-and-ddc.md) or [step through a function in the debugger](tooling-and-debugging.md).

Part IV takes us back to the thermometer. This time it sends its location first. It promises three bytes for the name and sends only two. In [Systems idioms](systems-idioms.md), you'll spot the missing byte and keep a name while you reuse the buffer for the next message.

## Reading the examples

Listing 1.2a is the first example in Part I, Chapter 2. Unless the chapter says otherwise, save one qq listing at a time as `main.qq`. Replace the previous listing each time. That way the line numbers in your file will match the ones in the book.

- Use `qq run main.qq` to run a program.
- Use `qq test main.qq` to run its tests. Check how many ran.
- Use `qq check main.qq` to ask the compiler to check the file without running it.

Some listings are meant to fail. Run them as written first. In `main.qq:2:14`, the compiler is pointing to line 2, column 14. Try explaining the message in your own words before you look at the fix. Then make the change and run the command again.

You can look up a code with `qq explain E130`. For an error in your own program, substitute the code you saw. The [table in the diagnostics walkthrough](diagnostics-walkthrough.md#rules) suggests where to start when a message mentions a move or a borrow.

## Looking up a rule

To see whether your compiler has a command, try `qq help` followed by its name. In [the package exercise](trust-and-auditing.md#check-a-dependency-before-granting-access), `qq help pkg-audit` shows you how to use the command in a build from the current source. The published v0.8.21 SDK reports `unknown command 'pkg-audit'`. Both can print `qq 0.8.21` when you run `qq --version`.

The [language specification](../../SPEC.md) defines the rules. The [stability guide](../../STABILITY.md) tells you which parts you can count on between releases. Keep those two handy when you're deciding what to expose in a library.
