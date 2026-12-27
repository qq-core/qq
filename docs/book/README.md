# The qq Book

A thermometer sends four readings. Two of them reached 20 degrees. How would you write a program to count them? What should it do if a reading is missing, or if the last message ends halfway through a number?

We'll start with that little program. As we add to it, we'll have a reason to ask how qq represents a value, who can change it and how to tell the caller that something went wrong.

## Who this book is for

If you've written a function and a loop in another language, you have enough to get started. You can learn about pointers, borrowing and cleanup as we go. If you've used them before, try predicting what the compiler will say before you run an example.

[Install qq](https://qq-lang.com/install/) and open a terminal in an empty directory. You can also try the examples marked for the [playground](https://qq-lang.com/play/) in your browser.

## How to use this book

If you're new to qq, [start with four readings](getting-started.md). You'll run a program, change one character to make a test fail and fix it. The next few chapters build on that example.

- In [Syntax and types](syntax-and-types.md), you'll change two readings through a slice and see which values in the original array change.
- In [Structs, enums and interfaces](structs-enums-interfaces.md), we'll keep track of which sensor sent a reading and what happens when it goes offline.
- In [Optionals and errors](optionals-and-errors.md), you'll see why a reading of zero, an empty field and a bad number need different answers.
- In [Effects and capabilities](effects-and-capabilities.md), we'll test a sampling rule without relying on a random draw.
- In [Closures and modules](closures-and-modules.md), you'll give the same loop two different jobs and share it between packages.

### Where to go after Part I

Part II starts at a ferry terminal. You have a passenger's name in a buffer. Who frees it when you hand the ticket to the printer? [Ownership and cleanup](ownership-and-cleanup.md) follows the buffer. [Borrowing and views](borrowing-and-views.md) shows what changes when the printer just reads the name.

In Part III, we'll follow a request [from source to executable](compiler-pipeline.md). You can then [build the compiler itself](self-hosting-and-ddc.md) or [step through a function in the debugger](tooling-and-debugging.md).

Part IV takes us back to the thermometer. In [Systems idioms](systems-idioms.md), you'll read a name from a message, keep it while the next message arrives and test what happens when the last byte goes missing.

## Reading the examples

Save one qq listing at a time as `main.qq` unless the chapter gives you another filename. When you see a reference to Listing 1.2a, look for the first example in Part I, Chapter 2.

- Use `qq run main.qq` to run a program.
- Use `qq test main.qq` to run its tests.
- Use `qq check main.qq` to ask the compiler to check the file without running it.

Some listings are meant to fail. Run them as written first. Find the line the compiler points to, read the message and try explaining it in your own words. Then make the change in the text and run the command again.

## Looking up a rule

The [language specification](../../SPEC.md) defines the rules. The [stability guide](../../STABILITY.md) tells you which parts you can count on between releases. Keep those two handy when you're deciding what to expose in a library.
