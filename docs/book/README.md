# The qq Book

A thermometer sends four readings. You want to know how many reached the limit. Does a reading right on the limit count? What if the last reading ends halfway through a number?

[Start with four readings](getting-started.md). Write the rule in a few lines of qq, then write a test that would catch an off-by-one mistake. [Syntax and types](syntax-and-types.md) takes the same data apart, down to the bytes that hold it.

## Find your way through the language

- [Structs, enums and interfaces](structs-enums-interfaces.md) gives each reading a name and a place to come from. What should you store when the sensor goes offline?
- [Optionals and errors](optionals-and-errors.md) separates a reading of zero from an empty field or a bad number.
- [Effects and capabilities](effects-and-capabilities.md) shows you how to keep the clock, the network and the terminal out of the part you're testing.
- [Closures and modules](closures-and-modules.md) turns the counter into a small library and uses it from a second package.

## How to follow along

[Install qq](https://qq-lang.com/install/) to run the examples locally. You can also paste the playground examples into [the browser](https://qq-lang.com/play/).

Each qq listing stands on its own. Save one at a time as `main.qq`. Run a program with `qq run main.qq` and run its tests with `qq test main.qq`. For an example that stops at the compiler, use `qq check main.qq`. When a listing is meant to fail, the text gives the diagnostic to look for.

## Looking up a rule

The [language specification](../../SPEC.md) defines the rules. The [stability guide](../../STABILITY.md) tells you which parts you can count on between releases. Keep those two handy when you're deciding what to expose in a library.
