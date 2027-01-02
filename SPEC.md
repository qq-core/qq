# `qq` Language Specification (v0.8.25)

qq is a general-purpose programming language for coding agents. It uses static types. This specification follows the checkout. For a release, read the version that matches your compiler.

## Core Design Principles

### A program and a test

Here is a complete module. Save it as `greeting.qq`.

```qq
twice(n uint) uint: n*2

main() uses io:
 print_u(twice(21))

test "twice four":
 assert(twice(4)==8)
```

`qq run -t interp greeting.qq` prints `42`. `qq test -t interp greeting.qq` checks that `twice(4)` returns `8`. Both commands use the built-in interpreter. The `uint` after the parameter list is the return type. `main` declares `io` for printing.

### Lexical syntax

- **Compact ASCII syntax.** `min_u(a,b uint) uint: if a<b: a else: b` is a complete function from [the standard library](std/math.qq). Both parameters have type `uint`. The final expression gives the return value. See [how to measure source size and the cost of getting to tested code](bench/README.md#source-cost-per-verified-solution).
- **Statements.** Write one statement per line. Use `: stmt` for one statement or `{ ... }` for a block. Writing `: a; b` outside braces raises `E017`.
- **Blocks and records.** A colon before a braced `while` or `for` body is optional. An `if` statement with no `elif` or `else` also accepts `if ready: { start(); update() }`. With several branches, the colon is optional when the body can only contain statements, as in `else: { count++ }`. If a record would also fit, use plain braces for a block. In `pick(ok bool) Pair: if ok: {1,2} else: {3,4}`, both branches construct records. `qq fmt` removes optional block colons and keeps record colons.
- **Line breaks.** A local binding or assignment ending in `=` or `:=` takes one expression on the next line. That can be an `if`/`elif`/`else` chain. Indent the expression outside braces. Inside braces the indentation can stay the same.
- **Doc comments.** A `/// ...` comment describes the next declaration in `qq doc` and in hover text from `qq lsp`.

#### Split a condition

Children under 12 and students pay half the usual fare. You can split the condition after `||`.

```qq
fare(age uint,student bool) uint:
 if age<12||
  student:
  return 5
 10
```

Indent `student` farther than the `if` line. The colon ends the condition, so the body can line up with `student`. You can leave a blank line or a `//` comment between the two operands. Inside braces you can keep the same indent.

The same rule applies after a binary `&&`. To start the next line with the operator instead, put parentheses around the condition.

### Modules and visibility

- **1 file = 1 module, zero-import default:** Peer and `std/` modules auto-resolve `mod.sym` deterministically using scope-aware free-reference analysis (respecting local shadows so unused sibling modules are never loaded). Optional `import path/to/mod [as alias]`, wildcard `import mod.*`, and selective `import mod: A, B` (ambiguity on referenced collisions triggers `E118`). Explicit imports bind the resolved file. Aliases can distinguish files with the same stem, and a missing explicit import raises `E108` even when another file shares its stem. Lazy prelude exposes `Vec` and `Buf` without importing `std/vec` or `std/str` (zero overhead when unused or shadowed).
- **Visibility.** A top-level name is public by default. Prefix a function, method, `struct`, `enum` or explicit `const` with `pkg` to share it across files in one package. For example, `pkg log(n uint): print_u(n)` can be called as `part.log(1)` by a sibling module. In a struct, `pkg stamp uint` makes `stamp` package-visible. A leading `_` limits any of these names to its file, even with `pkg`. Existing identifiers such as `pkg(n)` and `pkg uint=7` keep their meaning. In a struct, `pkg uint` declares a public field named `pkg` and `pkg,count uint` declares two public fields.
- **Package boundaries.** Files in the nearest `qq.toml` source tree share a package. A nested manifest takes precedence. Outside a declared source tree the canonical directory defines the package. SDK and locked dependency roots are distinct from project sources. A direct reference or named import across the boundary gives `E113`. Wildcard imports skip inaccessible names. Public API listings omit package helpers and methods of package-local types.

### Functions and records

A struct literal can fill fields by position or by name. Suppose you have two hours and five minutes. Save this as `time.qq`.

```qq
struct Time: hr,min uint
Time.total() uint: hr*60+min

main() uses io:
 hr uint=2
 min uint=5
 print_u(Time{min hr}.total())
 print_u(Time{=min hr}.total())
```

Run `qq run -t interp time.qq`. The first call prints `302`. The first field, `hr`, gets the first value, `5`. You’ve asked for five hours and two minutes. Both fields take a `uint`, so the compiler accepts the swap.

The second call prints `125`. The leading `=` tells qq to use the names. `Time{=min hr}` means `Time{min=min hr=hr}`. Change the second literal to `Time{=min hr=hr+1}` and run it again. Now the program prints `302` and `185`.

- **Methods.** Define `Type.method(...)` at the left margin for a struct or enum. In `Time.total`, `hr` means `self.hr`. The receiver `self` has type `*Time`. With a mutable receiver, `self.hr++` changes one field and `*self=Time{1 2}` replaces the whole value. Assigning to `self` gives `E114`. A local named `self` hides the pointer. Bare field names still refer to the receiver.
- **Named arguments and defaults.** Arguments bind by name and evaluate once from left to right. In `f(b=g() a=h())`, `g` runs first. An unknown or repeated argument raises `E121`. Direct function and method calls, including generic calls, fill omitted trailing parameters at the call site without changing the `fn` or `Fn` ABI. Defaults resolve in the declaring module, before parameter names enter scope. Constant layout expressions such as `n uint=A.len` or `n uint=sizeof(A)` can use a named constant array. A nonconstant default or a required parameter after a default raises `E108`. Defaults in `extern` and `iface` declarations raise `E014`.
- **Field shorthand.** You can start shorthand partway through a literal. In `S{a=1 =b c}`, `=b` sets `b=b` and the following `c` means `c=c`. You can repeat the equals sign as in `Time{=min =hr}`. Once shorthand starts, each entry needs a field name. A bare `=` or an unnamed expression gives `E018`. Setting a field twice gives `E108`, even if you set it by position first.
- **Private struct fields.** Only the declaring module can read, write, take the address of or explicitly initialise a field whose name starts with `_`. The rule covers positional and shorthand initialisers, `with`, `f.get` and `f.ptr`. Access from another file raises `E113`, even in the same package. Field metadata remains visible. A literal can omit private fields under the usual initialisation rules.

### Constants and integer inference

An untyped integer constant keeps its exact value until qq knows which type you need. You can store `255` in a byte. Can you compare that byte with `256`? Save this as `widen.qq`.

```qq
main() uses io:
 x byte=MAX
 if x<LIMIT: print_u(x)
 print_u((x as uint)+256)

MAX=LIMIT-1
LIMIT=256
```

Run `qq run -t interp widen.qq`. The first call prints `255`. A comparison can widen its operands, so `x<LIMIT` compares `255` with `256`. The second call prints `511`. Here we widen `x` to a `uint` before adding `256`.

Change `(x as uint)+256` to `x+256` and run `qq check widen.qq`. You get `E116`. The literal must fit the type of `x`, and the largest `byte` is `255`. Restore the original line and check again. The error is gone.

What if you write `print_u(x+LIMIT)`? With the named constant, the sum has type `uint` here. You get `511` again.

- **Declarations.** Top-level declarations can appear in any order. You don’t need headers or forward declarations. qq has no macros. In `write(a,b []uint)`, both parameters take a slice of `uint`. You can read through `const *T`. Writing through it gives `E114`.
- **String constants.** `NAME="qq"` and `const MAGIC str="QQ\0v7"` name immutable data. Aliases and forward references work here too. Use `NAME.len` in a constant expression or an array length, as in `const N=NAME.len` and `buf byte[N]`. String constants also work as default arguments and in `match` patterns, including alternatives joined with `|`.
- **Integer constants.** An untyped constant such as `MAX` or `const NEG=-1` fits any integer type that can represent its value. This applies to aliases and folded expressions in constant and array initializers, locals, arguments, defaults, fields, returns and arithmetic. If the value doesn’t fit the required type, qq reports `E116`. For example, `x byte=LIMIT` fails because `256` is too large for a byte. Comparisons and membership tests can widen operands, as in `x<256` and `-1<x`. An explicitly typed constant such as `const K uint=1` follows the rules for a variable of its type.
- **Signed range offsets.** A range index stays `uint`. When both bounds fit `0..=0x7fff_ffff_ffff_ffff`, a direct index or its difference with another proven nonnegative `int`-sized value can flow into an `int` or `?int` destination. For example, `for x..640: dx int=x-320` produces offsets from −320 through 319. The rule applies to either subtraction order and nested ranges such as `for col..row`. It leaves untyped results and intermediate operations unsigned. An unknown `uint` bound still needs an explicit conversion.
- **Bounded integer results** can flow into narrower integer destinations in bindings, assignments, arguments, fields, arrays and returns. A bitwise `&` with a known nonnegative mask on either side bounds the result by that mask. For unsigned `x` and a known nonnegative count `k`, shifts use the width of `x` and the effective count `k & 63`. A right shift bounds the result by the type’s maximum shifted right. A left shift uses the proven upper bound of `x` only if shifting that bound loses no bits. For unsigned results, `x % n` with unsigned `x` and positive `n` is bounded by `n - 1`. The checker uses integer literals, character literals, resolved integer constants and type sizes or alignments for these bounds. These bounds compose through `|`, `^` and `+` when both operands are provably nonnegative. Bitwise results fit the wider bit range of the operands. For addition the sum of the upper bounds must fit. Each operation keeps its own width, operand checks and effects. With `x uint`, `b byte = x & 255`, `b = (x & 15) << 4`, `b = 0x80 | (x & 63)` and `b = 48 + (x >> 61)` fit. Both `b = x & 256` and `b = (x & 255) + 1` fail with `E116`. Use `as` for intentional truncation.

## Types

### Scalar types

- **Unsigned:** `byte` (`u8`), `half` (`u16`), `word` (`u32`), `uint` (`u64`, `usize`, default for untyped params/fields)
- **Signed:** `i8`, `i16`, `i32`, `int` (`i64`, `isize`)
- **Floating-point:** `f32`, `f64` (IEEE-754). Exact representable untyped integer literals and constants (incl. negative values, `const` arrays, defaults, and folded targets such as `3 * 2.5 -> 7.5` and `const F f64 = 1/2 -> 0.5`) promote cleanly to `f32`/`f64`, and `f32` widens cleanly to `f64` in mixed float operations (`+`, `-`, `*`, `/`, comparisons, `in`, chains). Mixing explicitly typed integers and floats requires a cast. Bitwise/shift operators on floats or float/bool shift counts fail with `E116`. Casting a float to `bool` compares it with zero (`±0.0 -> false`, `NaN -> true`). Casting a boolean or a non-owning fieldless enum to a float uses its numeric value.
- Use `bool` for `true` and `false`. A function with result type `void` returns no value.

### Records, tuples and optionals

What’s the difference between `db=` and `db`? One has an empty value. The other has no separator. Save this as `pair.qq`.

```qq
size(s str) ?uint:
 p=str.split_once(s,"=")?
 p.1.len

main() uses io:
 for s in ["db=17","db=","db"]:
  if n=size(s): print_u(n)
  else: puts("missing")
```

Run `qq run -t interp pair.qq`. You see `2`, `0` and `missing` on separate lines. The `if` asks whether there’s a value. Zero counts.

`str.split_once` returns `?(str,str)`, an optional pair. If there’s no `=`, the final `?` on the second line returns `none` from `size`. Otherwise it unwraps the pair. The key is `p.0` and the value is `p.1`.

`p.1.len` counts the bytes in the value. It’s a `uint`. Since `size` returns `?uint`, qq wraps the count for you, even when it’s zero.

Remove the `?` at the end of the second line and run `qq check pair.qq`. You get `E109` at `.1` because `p` still holds an optional. Put the `?` back and check again.

- **Records and variants.** Use `struct` or `packed struct` for named fields. An `enum` can be a 4-byte `u32` tag or a tagged union with payload fields and methods. Given `enum Colour: Red, Green`, write `Colour.Red` or, where qq expects a `Colour`, `.Red`. A bare `Red` in an expression gives `E108` unless it names a separate binding. An `iface` is a 16-byte pair `{data, vtbl}` for structural dynamic dispatch.
- **Tuples.** Read the two parts of a tuple `(A,B)` with `.0` and `.1`, or unpack them together with `a,b=pair()`.
- **Optionals.** A value of type `?T` holds a `T` or `none`. Use `if x=opt:` or `while x=opt:` to bind a present value. Use `opt ?? fallback` to supply a default. The `??` operator binds more tightly than comparisons and less tightly than bitwise OR. For example, `opt ?? 0 == n` means `(opt ?? 0) == n`.
- **Leaving early.** On `none`, `opt?` returns `none` from a `?R` function or fails the current test. With `x=opt else return`, you choose how to leave. The `else` arm can use an error tag, `return`, `break`, `continue`, `fail` or a block. You can also use `opt else ...` after `return`, as a function’s final expression or inside an expression such as `f(opt else ...)`.
- **Nested optionals.** Converting `T` to `?T` adds one present layer. Given `x ?uint=none`, `y ? ?uint=x` has a present outer layer and an absent inner value. With `y ? ?uint=none`, the outer layer is absent.
- **Testing for absence.** `opt==none` and `opt!=none` test only the outer layer, in either operand order. The test evaluates `opt` once, leaves a named owner usable and drops a fresh owning result.
- **Comparing values.** If the payload supports equality, `?T` supports `==` and `!=` with another `?T` or with exactly `T` in either order. Both operands run once from left to right. Two absent values compare equal. Two present values compare by payload. A plain `T` gains one present layer. For example, `s?[i]=='x'` is false when the index is out of bounds. Ordering optionals and using them in comparison chains or membership lists give `E116`.

### Arrays, views and pointers

You want to lower one price for a sale. Will the original price change too? Save this as `prices.qq`.

```qq
main() uses io:
 prices=[12,15,20]
 sale=prices
 sale[1]=10
 print_u(prices[1])
```

Run `qq run -t interp prices.qq`. You get `15`. The numbers in this array can be copied, so `sale=prices` gives you a separate array. The first index is zero. You changed the second price in `sale`.

Replace `sale=prices` with `sale=prices[..]` and run it again. Now you get `10`. The slice `prices[..]` borrows all three elements. Writing through it changes `prices`.

Try `sale const []uint=prices` instead. Run `qq check prices.qq`. You get `E114` at `sale[1]=10` because this slice only lets you read the prices. Remove the assignment to `sale[1]` and check again.

- **Slices.** A slice carries a pointer and a length. Use `[]T` to read and write elements or `const []T` to read them. An array or writable slice can supply a read-only argument without a copy. Read-only arguments may overlap, as in `dot(xs,xs)`.
- **Read-only views.** You can rebind a local view. Indexing and reslicing preserve read-only access. With `xs const []T`, `&xs[i]` gives a `const *T`. A `*T` lets you write through the pointer.
- **Indexing.** Slices, `Vec<T>` and `Buf` support checked indexing and slicing. Use `v[i]` to read, `v[i]=x` to write, `&v[i]` for a pointer and `v[lo..hi]` for a slice. Use `v?[i]` to get `none` when the index is out of bounds.
- **Array lengths.** In `T[N]`, use an integer literal or constant, a named type’s `.size` or `.align`, or a constant string or array’s `.len` for `N`. Types and stack frames have a 1 GiB limit (`E117`).
- **Reading a length.** Even when the length is known at compile time, a fixed array’s `.len` evaluates its receiver once. Calls, index checks and `?` still run. For example, `read()?.bytes.len` propagates a read error.
- **Constant arrays.** Declare an immutable scalar array with `const K T[N] = [...]` or let qq count the elements with `const K T[_] = [...]`. The array lives in `.rodata`. A slice of it is read-only. Converting or slicing it to writable `bytes` or `[]T` gives `E114`.
- **Arrays of owners.** Passing a named local array `a` to a `const []T` parameter or using it to initialize a `const []T` local or field borrows the same storage as `a[..]`. The array keeps its cleanup. Passing it to a `T[N]` parameter moves it. Reading `a` after the move gives `E123`. Reading an earlier slice of it gives `E130`.
- **Record fields.** Initializing a `T[N]` field copies a copyable array and moves an owning one. Copied elements keep any references they contain. A slice field borrows its backing storage.
- **Borrowing two fields.** A direct call such as `copy(row.left[..n],row.right[..n])` can borrow separate inline array fields when the function keeps neither argument and the elements contain no references. Stored slices and pointers require separate alias checks.
- **Borrowing from a buffer or vector.** Where a type is expected, a `Buf` can supply a `str` or `const []byte`, and a `Vec<T>` can supply a `const []T`. The owner or a pointer to it lends the data without copying it. For example, `s str=b` borrows the buffer and `s=b` moves it into a new local. Finish using the view before changing or closing the owner. A writable slice still needs an explicit mutable view.
- **Byte views.** `str` and `const []byte` can be passed to one another. Both accept `bytes` for reading. Converting a string or read-only byte view back to writable storage requires an explicit `mem` boundary. A function accepting `const []T` can fill a `fn([]T)` slot with the same result and element type, including `fn(bytes)` for `const []byte`. The reverse conversion is rejected.
- **Arrays and slices.** In `struct Groups {a, b: [3][]byte, c: []byte[3]}`, `a` and `b` each hold three byte slices. `c` is a slice of three-byte arrays. `T.name` and `qq sigs` preserve the distinction.
- **Vector literals.** When the expected type is `Vec<T>`, `[a,b]` builds a vector. For example, `xs Vec<uint>=[1,2,3]` requires `alloc`. An empty vector `xs Vec<uint>=[]` needs no allocation. Without that context, `xs=[1,2,3]` builds a fixed array.

### Function pointers and closures

- A `fn(A, B) R` value is a non-capturing function pointer. It is non-null in safe code. Use `fn() uint!Read` to declare a pointer with an explicit nonempty error set. Handle its errors with `catch` or propagate them with `?`. A scoped closure `Fn(A, B) R` is a stack-allocated `{env, fn}` pair that cannot escape its scope. Write `|x| expr`, `|x, y| { ... }` or `|x|:` followed by an indented body. A compatible top-level function can supply a scoped closure without captures.
- **Owned closures.** `move |b byte| { ... }` creates a closure you can return and call repeatedly. Each literal has its own opaque inferred type. Use `move ||` for an empty parameter list. Follow the list with a braced block or a colon and a body on the same line or on indented lines. A name such as `move` in `move || ready` can still serve as the left operand of logical OR. Parameters can use records, pointers, views and scoped `Fn` callbacks. You can omit a type when an `OwnedFn` signature supplies it, or group names as in `move |x,y uint| { ... }`. Parameter names must be unique except for `_`, and `self` is reserved here. The body determines the result and inferred error set. A closure can return an owner or a view of an argument under the usual ownership and borrow rules. A reference to a capture cannot escape through the result, an output argument or a global. Handle errors at the call or propagate them with `?`. Effects count at invocation.

  Captures come from self-contained locals and by-value parameters. Scalars copy. Owners initialized at declaration move into the closure. You cannot capture owners managed by `use` or `defer`, data pointers, borrowed views, arena-backed values, `self` or outer captures. To read a capture from a nested scoped closure, bind a local pointer first.

  You can mutate a captured owner or replace it directly by name, as in `marks=str.buf_new()`. The new value is evaluated before the old one closes. Dropping the closure closes the current value. This rule requires a live, nonzero-sized owner and does not extend to its fields, indexed elements or writes through a pointer. You cannot close the capture manually or move it out.

  ```text
  import std/str
  progress() uses alloc:
   marks=str.buf_new()
   move |b byte| {
    marks.push_byte(b)
    marks.len
   }
  main() uses alloc:
   tick=progress()
   assert(tick('.')==1)
   assert(tick('!')==2)
  ```

  Checked signatures show the result of `progress` as `<closure(b byte) uint uses alloc>`. This label describes a call. Inside a generic record it appears as `Box<<closure(b byte) uint uses alloc>>`. Different closure types can share a label. You cannot use it as a type annotation.
- **Storing different closures together.** A binding, parameter or return type of `OwnedFn(A, B) R` gives different `move` closures a common type. The signature supplies omitted parameter types and guides result inference. A fallible `OwnedFn` needs an explicit nonempty error set. `OwnedFn(uint) uint!timeout(uint)` can fail with a `uint` payload. Use `catch` to recover at the call or `?` to pass the error on. Parenthesise a returned callback type to keep its errors and effects separate from the factory’s.

  ```text
  step(up bool) (OwnedFn(uint) uint) uses alloc:
   if up: move |x| { x+1 }
   else: move |x| { x-1 }

  main() uses alloc:
   f=step(true)
   assert(f(41)==42)
   f=step(false)
   assert(f(43)==42)
  ```

  Converting a concrete closure to `OwnedFn` allocates storage for its captures and requires `alloc`. Moving an existing `OwnedFn` transfers that storage. Calls borrow it mutably, so each call sees the previous call's changes. Dropping the value closes its captures and frees the storage. If a later argument exits early, the temporary owner still runs its cleanup. Calling a named callback leaves it available for another call. Calling the result of a choice such as `(if up: f else: g)(1)` moves the selected callback into the temporary and drops it after the call.

  In `OwnedFn() uint uses state`, calling the closure requires `state`. Dropping it requires `state alloc`. The declared effects must cover the body and, together with `alloc`, cleanup of every capture. Even a capture-free `OwnedFn` is move-only, requires initialisation and stays on the current thread. A scoped `Fn` cannot supply an `OwnedFn`.

### Generics and compile-time reflection

Use a type parameter when a function works with several types. In `id<T>`, the argument and the result have the same type, `T`. Save this as `id.qq`.

```qq
id<T>(x T) T uses io:
 puts(T.name)
 x

main() uses io:
 b byte=id(9)
 print_u(b)
```

Run `qq run -t interp id.qq`. It prints `byte` then `9`. The literal `9` fits in a `byte`, so qq can infer `T` from the type of `b`. Change the binding to `b=id(9)` and run it again. Now `T.name` prints `uint`, the default for `9`.

Try `b byte=id(9 as uint)` and run `qq check id.qq`. You get `E116`. The argument already has type `uint`, so `id` returns a `uint`. Use `b byte=id(9)` or pass the type explicitly with `b=id<byte>(9)`.

- **Specialization.** qq generates code for the concrete types you use. Structs, enums and methods can also take type parameters, as in `struct Vec<T>`, `enum Res<T, E>` and `Vec<T>.method(...)`. You can write `Foo<Bar<A, B>>()` and `x Box<Pair<uint, int>>=v` without spaces between closing brackets or before `=`.
- **Defaults.** If the arguments and result leave `T` open, a simple default can supply it. With `flag<T>(x T=true) T:x`, calling `flag()` gives a `bool`. Nonnegative integer defaults fall back to `uint`.
- **Limits.** If you get `E020`, check the depth and the total number of specializations. The depth limit is 64. Functions, methods, structs and enums share a limit of 16,384 specializations in this checkout and 8,192 in the 0.8.23 SDK. Each generated name can take up to 4,096 bytes. `qq` and `qqc` encode type arguments differently, so one compiler can reach the name limit first.
- **Enum iteration.** `for [i,] v in T.variants [if cond]:` expands in declaration order at compile time. `v.index` is zero-based, `v.name` is the declared spelling and `v.field_count` counts payload fields. `v.value` constructs a variant without a payload and retains its enum type. Filter mixed enums with `if v.field_count==0` before using `v.value`. `T.is_plain_enum` is true only for enums whose variants all lack payloads. Non-enums produce no iterations. The loop follows the same filtering, control flow and cleanup rules as `T.fields`. A concrete name like `Mode.kind` selects the declared variant. A type parameter or reflected field type such as `T.kind` or `f.type.kind` always selects the type property.
- **Compile-time reflection & type queries:** Zero-overhead compile-time type queries `T.name`, `T.type_id`, `T.kind` (`"int"`, `"uint"`, `"float"`, `"bool"`, `"str"`, `"bytes"`, `"void"`, `"ptr"`, `"slice"`, `"array"`, `"tuple"`, `"struct"`, `"enum"`, `"iface"`, `"opt"`, `"fn"`, `"closure"`), `T.field_count`, `T.variant_count`, `T.is_int`, `T.is_float`, `T.is_signed`, `T.is_pointer`, `T.size`, `T.align`, `T.has_close`, `sizeof(T)`, and `alignof(T)`. Compare `T.type_id` and `U.type_id` for exact type equality within one compilation. These `uint` values distinguish declarations in different modules and different generic arguments. They can change between builds. A parenthesized pointer or tuple can be queried directly, as in `(*int).is_pointer`, `(int,str).kind` or `(T,*T).size`. A tuple type operand requires at least two elements. Names in these operands must resolve to types. Local values, enum variants and struct value fields keep their usual precedence. Compile-time field iteration `for [i,] f in T.fields [if cond]:` unrolls over struct and tuple fields (0 iterations on empty/non-aggregate types) with `f.name`, `f.offset`, `f.index`, `f.size`, `f.type` (usable in generic type arguments `foo<f.type>(...)` and nested `for g in f.type.fields:`), `f.get(v)` (direct field read on value or `*T`), and `f.ptr(v)` (mutable `&v.<field>` preserving `const *T`, `std` invariant, and `E122`/`E130` safety checks), plus compile-time `if`/`elif`/`else` and `match` branch pruning on reflection predicates with lexical drop/defer scopes and `break`/`continue` semantics preserved across Stage 0 and Selfhost, and pure `comptime_error("msg")` for compile-time generic type guards on live branches (`E116` at the caller instantiation site, zero effects).

## Declarations

### Declaration forms

The examples below can appear together in one module. `Region.take` updates a record and returns the starting offset.

```text
import std/str as s
import std/vec: Vec

PAGE_SIZE=4096
const MAGIC byte[_]=[0x7f,0x45,0x4c,0x46]
mut counter=0
extern strlen(p const *byte) uint uses mem req (p as uint) != 0

iface Writer:
 write(p const *byte, n uint) int uses io
 flush() uses io

type NetErr=badcert|dns|tcp|timeout|tls
type FastErr=NetErr-timeout

enum State: empty occupied dead
enum Val:
 nil
 num(int)
 pair(a uint, b uint)

struct Box<T>: val T
Box<T>.get() T: val

packed struct Elf64Hdr:
 ident byte[16]
 kind half
 machine half

struct Region: next end

/// Reserve a byte range and return its starting offset.
Region.take(n uint = PAGE_SIZE) uint!memory:
 next<=end && n<=end-next else memory
 start=next
 next+=n
 start
```

### Typed errors and effects

A function’s error set tells you how it can fail. Its effects tell you what it can do. Save this as `count.qq`.

```qq
!read_count() uint: str.parse_u64("many")?

main() uses io:
 count=read_count() !badint: 0
 print_u(count)
```

Run `qq run -t interp count.qq`. It prints `0`. Replace `"many"` with `"12"` and run it again. It prints `12`.

`str.parse_u64` returns `uint!badint`, a `uint` or the error `badint`. The `?` passes the error to the caller of `read_count`. The `!` before the function name asks qq to infer the error set. You can also write `read_count() uint!badint` to name the error yourself.

Remove `!badint: 0` and run `qq check count.qq`. Even with `"12"`, qq reports `E112` because the call can fail. Put the handler back to use zero on failure. Now remove `uses io` and check again. You get `E105` because `print_u` needs `io`.

- **Error sets.** List the errors after the return type with `!a|b` or name an error set with `!Alias`. Use `A - b` to remove `b` from `A`. An explicit `!` still requires handling when the inferred set is empty.
- **Fallible calls.** Handle the error with `catch` or an inline handler such as `!tag:`, propagate it with `?`, or discard the result with `_ = ...`. On a fallible optional, the first `?` propagates errors and leaves the optional intact.
- **Inline handlers.** Group tags in one handler with `!open|read: fallback`, `!open|read: { ... }`, or `catch { open|read: fallback }`. Grouped and nested inline handlers require the colon so that `pick(1 !a|b {3})` remains a three-argument call. Enclose a nested handler in parentheses or a block, as in `fetch() !open: (retry() !timeout: 0)`. An inline fallback without delimiters ends at the next sibling handler. The first matching arm runs once. Inline handlers propagate unmatched errors automatically.
- **Handling errors in a condition.** If `read()` returns `T!E`, `if x = read() !_: none:` binds the successful value as `T`, even when it’s `0` or `false`. An arm that yields `none` skips the branch. In `while x = read() !eof|closed: none:`, either tag ends the loop. Other errors propagate. Owned values follow the usual cleanup rules. Only an explicit `none` fallback in an `if` or `while` binding lifts the result to `?T`. A handler that exits leaves the success type unchanged.
- **Catch blocks.** Write a list of handlers inside `catch { ... }` or put them on indented lines after `catch:`. Use braces for the list inside parentheses. A tagged or wildcard handler can have its own indented body after its colon. A partial catch remains fallible until handled or propagated with `?`. A wildcard (`_`) must stand alone. Unbraced `catch a|b` keeps its bitwise-OR fallback meaning. Consumed `catch` arms must yield a compatible type or diverge.
- **Structural error tags** use a deterministic non-zero 32-bit FNV-1a hash. `0` means success.
- **Typed error payloads.** In `type Read=eof|bad(uint)`, only `bad` carries a value. Raise it with `fail bad(3)`. In `read() catch {bad(n): n,eof: 0}`, `n` is a `uint`. A grouped handler can bind a value if every tag in the group carries the same type. `?` forwards the tag and its value together. See [payload ownership and examples](STABILITY.md#typed-error-payloads-evolving).
- **Effects (`uses ...`):** Unified bitmask: `mem`, `alloc`, `io`, `net`, `mmio`, `panic`, `sync`, `state` (enforced on public functions and `iface` methods), plus `div` (tracked informatively). File-private and `pkg` functions infer effects. Public callers declare the effects they use. `test` blocks infer their effects. Reading, replacing or taking the address of a `mut` global requires `state`. A direct call to `load`, `store`, `add`, `sub`, `xchg`, `cas`, `inc` or `dec` on a file-private `sync.Atomic` in its declaring file requires only `sync` for the receiver. Direct reassignment (`_g = ...`) and address-of (`&_g`) on a file-private `sync.Atomic` global are rejected (`E114`) so callers always update it atomically. For example, [`std/log`](std/log.qq) uses `_min_lvl.load()` to check the log level. `const` globals remain pure, and `trust` masks only `mem`. `state` is a contextual identifier outside `uses` lists, and `std/par` workers reject unsynchronized `uses state` callbacks and owned closures with `E134` (use `par.SharedLock` for cross-thread shared mutation). Function pointers `fn(...)` charge callee effects at capture site.

### Interfaces and contracts

- **Structural interfaces (`iface`):** Go-style structural satisfaction with zero `impl` boilerplate. Boxing checks that concrete enforced effects are a subset of the interface method's effects. Mutable `*S` coerces automatically (`const *S` cannot be boxed into mutable interfaces). Vtables are populated inside `init_fn` with zero relocations.
- **Contracts and loop invariants.** `req <bool>` checks a precondition (trap `0x02`) and `ens <bool>` checks a postcondition (trap `0x03`). Use `ret` in `ens` for the return value. A successful return evaluates `ens`. Inside it, `return` and optional `?` would start the same check again and give `E116`. Use `??` for a missing value. Error propagation still runs cleanup and skips the remaining postconditions. A loop invariant `inv <bool>` traps with `0x06` on failure. These keywords are contextual and remain available as identifiers outside clause positions. The verifier records `req` and `ens` on `extern` declarations as `assumed`. By default, qq checks all three at runtime unless it proves a check redundant. `--release` omits loop invariant checks and keeps unproved `req` and `ens` checks. Only `--release --unchecked` drops the remaining `req` and `ens` checks from compiled code. The self-hosted interpreter (`qq run -t interp`) keeps both checks even with those flags.
- **Ownership in contracts.** Moving or closing an owning parameter in `req` or `ens` gives `E123`. Replacing it in `ens` also gives `E123` because the body may already have moved it. A successful postcondition must leave `ret` live. If a postcondition propagates an error, qq closes the pending result unless the condition moved it, for example with `fail bad(ret)`.

### Ownership and cleanup

An owning local is cleaned up when execution leaves its scope. Moving it transfers that duty. Use a `use` binding when the value should stay in the current scope. Trying to move it out or close it yourself gives `E123`.

Save this as `tickets.qq`. Each ticket prints its number when it closes.

```qq
struct Ticket: number uint

Ticket.close() void uses io: print_u(number)

main() uses io:
 first=Ticket{1}
 second=Ticket{2}
```

Run `qq run -t interp tickets.qq`. It prints `2` then `1` because qq closes the tickets in reverse order. Add `first.close()` as the last line of `main`. Now it prints `1` then `2`. qq closes each ticket once.

**Initial values in maps.** A counter prints its final value when the map closes. Save this as `counter.qq`.

```qq
import std/map
struct Counter: n uint
Counter.close() uses io: print_u(n)

main() uses io alloc:
 use counts=map.new<uint,Counter>()
 item=counts.get_or_put(7,Counter{3})
 item.n++
```

Run `qq run -t interp counter.qq`. The counter starts at `3`. After the increment, closing the map prints `4`.

Replace `counts.get_or_put(7,Counter{3})` with `counts.entry(7)` and run `qq check counter.qq`. You get `E133`. For a missing key, `entry` fills the value with zeros. The compiler needs to know whether `Counter.close` can handle that state.

Zero is a valid count here. Change `struct Counter` to `@zero_valid struct Counter` and run the program again. It prints `1`.

Use `@zero_valid` on a record or enum only if its zero value is valid for cleanup. For the declaration to cover `close`, define both in the same module. The compiler also checks record fields, the first variant of an enum and the elements of a nonempty array. If a field needs a non-null pointer, supply an initial value with `get_or_put`.

- **Automatic deterministic destruction.** An infallible zero-argument `T.close() void` overrides structural cleanup. A fallible or non-void zero-argument method gives `E116` at cleanup. Overloads with arguments do not participate. Otherwise a cached helper per type drops inline struct, packed struct and tuple fields in reverse order, the active enum payload, a present `?T` and `T[N]` elements in reverse. For `T[0]`, `has_close` is false. Recursion stops at pointers and slices. `use`, `T.has_close` and `drop_val(&x)` use the same plan. `drop_val` evaluates its operand once even for a non-owner. Generic `close` bodies follow the usual inference and specialization limits. Type-dependent cleanup effects propagate to callers after specialization. Enforced effects must be declared by public non-generic callers (`E105`) and allowed by `iface` methods (`E116`). They are forbidden in global initializers (`E105`).
- **Scope exit.** Owning locals, by-value parameters, optional bindings and named match payloads drop in reverse binding order on fallthrough, return, `?`, `break` and `continue`. Transferring a value or explicitly closing it disarms its cleanup. The compiler uses static drops where possible and flags for conditional moves and closes, including short-circuit expressions. Ignored owning siblings in a destructuring match drop in source order on arm entry. Ambiguous closes and implicit cleanup of partially closed owners give `E123`.
- **Replacement.** For `x.buf=next()?`, evaluate the destination once, then the new value. On success, close the old live field before storing the new one. If `next()` fails, the assignment skips both the replacement close and the store. Normal scope cleanup still applies. `with &x` binds the same storage, even across a later shadow of `x`. A proven empty field needs no second close. For a direct pointer parameter `p`, `p.close()` or `drop_val(p)` on every incoming path permits a whole reset with `*p=value`. Prepare a fallible value before dropping the old one. An unproved owning write through a pointer, slice or projected field gives `E123`. Prefer returning the new owner and assigning it at the caller.
- **Call arguments.** If a later operand exits early, completed temporary owners in calls, structs, arrays, tuples and enum constructors close in reverse evaluation order, as in `send(mk(),read()?)`. Named owners keep their original cleanup until the call starts or the aggregate is complete. At dispatch the callee owns by-value arguments, including when it returns an error. In `mk().read()` with a fresh owner and an independent scalar result, the caller closes the receiver after the call, before entering an error handler. In `fs.mkdir_all(path.join(root,name))`, the callee borrows a `str` from the fresh buffer. A method such as `.as_str()` can also lend a view if it cannot fail and all its arguments are omitted or use their constant defaults. The caller closes the owner on success, failure or early exit from a later argument. Bind the owner first if the view needs explicit arguments or the consumer may retain the string.
- **Discarded values and projections.** Fresh discarded owners (`mk()`, `_=mk()`, ignored branch results and unpack discards) drop before the next statement. Reading a copied scalar or optional scalar from a proven fresh owner (`mk().n`, `mk().item != none`, `mk_vec()[i]`, `mk_buf().len`) preserves the result and drops the owner. Observing `.len` on a temporary array literal or a fixed array field of a proven fresh owner drops that owner after evaluating it. Named arrays remain live. With `--warn-leaks`, `E131` still flags projections returning borrows or owners and factories whose freshness is unknown.
- **Ownership in control flow.** `if x=opt` takes the owning payload when present. With an owning `T`, `if x=*p` borrows the payload read-only through `p const *?T`. The same rule applies to `if x=r.item` when `r const *Row` points to a record with `item ?T`, and to `elif` and `while` bindings. The optional keeps its cleanup. For `item ?str.Buf`, use `if x=r.item: return x.len` and handle absence afterward. A guard such as `x=r.item else return 0` would move the payload and is rejected. Binding an owning field through a mutable pointer or a record value still fails. To take the value from a mutable record and leave `none`, import `std/opt` and call `opt.take(&row.item)`. Other owning bindings transfer the selected operand when evaluated. After `if send: take(job)`, the caller cleans up `job` on the skipped path. Reinitialize it before reading it after the branches join. A match on an owning temporary must cover every variant or include a wildcard. When the arm takes no owning payload, the temporary closes before the arm body runs. Loop exit includes effects of the final failed condition. A rejected filter still advances the loop with the effects of evaluating that filter.

### Borrowed views and calls

A view remains usable while its backing storage is valid on every path to its use. Include deferred reads and later loop iterations when you work out the last use. A call can return a view or save one through another argument. Use `qq ownership` to inspect `return_from` and `may_store`.

- **Moving a buffer.** After `message=pending.as_str()` and `ready=pending`, you can assign a fresh buffer to `pending` and still read `message`. The bytes now belong to `ready`. This also works for a view of a direct buffer field when you move its entire record. If `ready` already owned a buffer, the assignment closes that old buffer and invalidates its views.

  The form of the view matters. For a numeric vector, `v=pending[..]` and `v const []uint=pending.as_slice()` follow a direct move between locals. A read after the move gives `E130` for other forms, such as `message str=pending` or `v=pending.as_const_slice()`. Take a fresh view from `ready` in that case.
- **Borrowing a temporary owner.** A direct free function can borrow a proven fresh struct (`read_item(&Leaf{2})`) or one scalar field (`peek(&fresh().n,gate(ok)?)`) through `const *T`. The caller closes the owner once on success, before handling a call error, or when a later argument exits early. Cleanup effects count toward the caller. The compiler must prove the borrow is read-only and cannot escape. The function must have fewer than 64 parameters, with only scalars or optional scalars besides the pointer. It must return `void` or a scalar, with at most one optional or fallible wrapper. Bind the owner first for other calls, including consumers that use `mem` or call an external function.
- **Saving a view.** In safe code, `s=str.repeat("x",3).as_str()` gives `E122`, even after reslicing or in one `if` or `match` arm. Bind `b=str.repeat("x",3)` before `s=b.as_str()`. Likewise, bind the vector before saving `&v[0]`. In `puts(str.repeat("x",3))` the owner closes after the call. Binary `==` and `!=` also keep a fresh owner alive through the comparison, as in `str.repeat("x",3)=="xxx"` or `id.to_str()==expected` for a UUID. Operands evaluate left to right. Acquired owners close in reverse order, including on early return. In `f"{make(ok,1)?.view()}"`, including inside `buf.push`, an infallible `str` method called without explicit arguments can lend a view from a proven fresh owner. The owner closes after the formatter copies the text.
- **Stored views.** Replacing an entry in a local array or vector of `str` or `const []T` changes the entry, leaving the viewed data untouched. A vector can hold two views of the same input. The same rule applies through a local record's methods when the checker can verify that its fields contain only scalars, immutable views or vectors of those views. This check visits at most 32 nodes including the root and each nested field. Mutating the input can still invalidate both views, and overwriting an entry invalidates a pointer to that entry.
- **Inline storage.** A view can outlive an inner block within the same function, even when an inline array belongs to a temporary receiver. See [`first = _block_row(c).0.text()[..2]`](tests/qq/closures.qq).
- **Sibling fields.** A non-retaining call can pair a mutable field with a direct view of separate storage, as in `draw(&ui.list,ui.scratch)` or `copy(dst[..],src)` with numeric vectors. A named `str` or `const []T` view can keep its field when the checker proves a single origin. For example, after `s=src.as_str()`, both `dst.push(s)` and `emit(&dst,s)` can reuse `s` when `src` and `dst` are separate inline buffers. If a branch or loop can redirect `s` to `dst`, the call still conflicts. An indexed receiver like `files[0].read(buf[..])` also works with trailing defaults. Stored pointers in distinct fields can still alias. For a direct parameter or method receiver, a pointer to a flat record in one vector can survive an indexed store to a sibling vector. Writing a numeric field through the pointer preserves its origin. For example, `r=&a[0]; r.n++; b.push(Row{r.n}); r.n++` also works when the receiver stores independent vectors of plain numeric records. Growth of `a` invalidates `r`. Growth of a sibling requires a direct field and a storage layout the checker can fully inspect within 32 nodes. Stored references or ambiguous origins prevent that proof. Both `a[i]` and `self.a[i]` identify the same receiver field. This proof tracks the first 64 parameters, counting the receiver first.
- **Nested arguments.** In `take(&x,bump(&x))`, the outer call can reserve a stable address until the inner call has produced a scalar. For `b.ids.push(b.issue(b.ids[i]))`, the index read copies a scalar and `issue` must leave the reserved field valid. Inside a method, `ids.push(issue(ids[i]))` and the explicit `self` spelling follow the same rule. Overlapping mutable arguments at dispatch still give `E132`.
- **Local function pointers.** With `submit=par.pool_submit<Job>`, repeated calls can reuse the pool. The checker uses a named infallible free function’s borrow, mutation and close summaries for a local with the same `fn` type and up to 63 parameters. For `second(x,y str) str: y`, both `cb=second` followed by `view=cb(x,y)` and `h=Handler{cb=second}` followed by `view=h.cb(x,y)` tie the view to `y` alone. Field paths such as `p.actions.cb` and `items.0.cb` also preserve this information when each step comes from a fresh record or tuple literal stored by value. Copying the function pointer to another local or into a literal preserves its target. The same holds when copying the entire local record or tuple to another local. Reassigning, capturing or taking the address of a binding discards that information for the binding and any copies derived from it. Writing a field, calling a method on the record or using it with `with` has the same effect. Calls in `trust`, `defer` or functions declaring `mem` stay conservative. If the target is unknown or `cb` is reassigned, the checker keeps both inputs as possible sources of the view. An unknown callback may close an owner passed by mutable pointer. Calls remain indirect and effects still count at capture.

### Disjoint mutable slices

#### Two adjacent slices

For a direct call to a free function that retains no inputs, `left=a[..m]` and `right=a[m..]` can be passed as `f(left,right)` or used inline. Use one local array or slice of integers, floats or booleans and the same local `uint` split point.

A copy or subslice of `right`, such as `r=right` or `right[..]`, stays on its side of the split. Bounds inside `right` are relative to `right`. After `f(left,a[m..])`, a write to the right half leaves `left` usable. Trailing constant defaults are allowed. Assigning `right=a[m..]` establishes the split again for later statements in that block. Changing the split point or source descriptor can invalidate the proof. Taking its address or capturing it in a closure has the same effect. Each slice still has its usual bounds checks.

The same slices also work as named or positional arguments to `counter.mix(left,right)` when `counter` is an independent local record containing only scalar data. This requires a non-owning receiver, a method with no `mem`, `trust` or retained inputs, and stable slice descriptors and bounds. For either kind of call, additional arguments can be numeric or boolean literals, scalar names or scalar fields read from names, as in `counter.mix(left,right,opts.gain)`. Bind calls and indexed reads before splitting. Receiver conflicts are checked separately.

#### More than two slices

Direct calls to non-retaining free functions and methods meeting the receiver and effect restrictions above can take adjacent slices in any order. For example, `counter.paint(a[j..k],a[..i],a[k..],a[i..j])` passes the third slice first. You can interleave the same scalar arguments as for a pair, as in `paint(z=high,ink=opts.ink,x=low,y=middle)`.

Supply all parameters explicitly, up to 63 in total. Use one local array or slice of integers, floats or booleans and the same stable local `uint` on both sides of each split. You can mix inline slices and stable named views. To reuse the views after the call, bind every slice first and pass all of them together. Each slice checks its bounds before the function runs. Equal bounds give an empty slice. Overlapping mutable arguments still give `E132`.

### Views from cursor records

A method on a local record can return a `str` or `const []byte` view of an input field or inline byte buffer. When the checker can trace the view to that field and prove the next call writes only scalar fields, advancing the cursor preserves earlier views. For example, `r=bytes.reader(input)`, `tag=r.take(2)?`, `n=r.u16_be()?`, `body=r.take(n)?` keeps `tag` usable. The same holds for `tag=r.take_str(2)?`. A handler that exits on every error path also preserves the success result.

A no-argument `next()` can return `Token` or `?Token` when both lexer and token have only numeric, boolean, plain enum and `str` fields and neither owns resources. Earlier tokens from `peek()` or `next()` stay usable when their strings borrow only from the lexer and advances change only scalar state.

A scanning helper can take the input string and a direct pointer to a position counter, as in [the XML reader](std/xml.qq). A local cursor with a single borrowed `const []byte` field and scalar state can pass slices of an input parameter back to its caller when all origins are incoming slices. See [the message decoder](examples/frames.qq). Replacing the source or growing its backing buffer still invalidates a live view. Use `qq ownership Reader.take --json std/bytes.qq` to inspect the compiler's evidence.

#### Returning a view

A fresh non-owning record can lend a view back to the caller if every `str` field comes from a `str` parameter or literal and its other fields are numbers, booleans or plain enums. This covers simple single-input constructors and one borrowed record bound by `if` or `while`. The result must borrow only from the receiver, without `mem` or `trust`.

A no-argument method may advance scalar state on the original record. For example, [cookie lookup](std/cookies.qq) saves `pair.value` and keeps reading the header before returning that value. With `page str`, `doc=html.parse(page)` and `pos=0`, a `while doc.next(&pos) as tag` loop can return `tag.attr("href")`. Replacing `doc` invalidates a live `tag`. Outside loops, writes confined to an `if` or `match` arm ending in `return` or `fail` preserve the proof on the surviving path.

### Moving and sharing values across threads

A value needs `Send` to move to another thread. To share a value through `par.Shared<T>`, its type also needs `Sync`. A `par.SharedLock<T>` can protect a `Send` value when its type lacks `Sync`. Hold one guard for a check and update that must happen together. A worker or its cleanup that uses `state` also gives `E134`. To share mutable data with that worker, put it in a shared lock and pass a handle to the worker.

- **Thread arguments.** `par.go(worker,job)` moves an owning `job` even if startup fails with `!thread`. On success, join the returned future once to get its result. Dropping an unjoined future joins the worker and discards its result. `par.go_void` returns a thread handle for a worker without a result. `Scope.go` joins the group on `wait()` or scope exit. In safe client code, arguments and results must be recursively `Send`. A `Buf` can transfer ownership. A borrowed `str` cannot. For shared reads, clone a `Shared<T>` handle and use `as_ref()`. For shared updates, hold a `SharedLock<T>` guard while using `as_mut()`.
- **Moved tasks.** `par.spawn(task)?` accepts an infallible zero-argument function or a concrete `move` closure. It copies plain function values and closures that capture only scalars. If a task owns a `str.Buf`, the call moves the task and drops it on startup failure. QQ infers `par.Future<uint>` for `counted`. Since `print_u` returns `void`, `writer` is a `sync.Thread`. Both handles join on scope exit.

  ```text
  import std/par
  main()!thread uses alloc sync io panic:
   x=21
   counted=par.spawn(move || { x*2 })?
   writer=par.spawn(move || { print_u(x) })?
   assert(counted.join()==42) // task result
   assert(writer.join()==0)   // thread status
  ```

  For void tasks, use `group.spawn(task)?` on a `par.Scope` to join workers together. On rejection, `par.pool_spawn(&pool,task)` drops any owned captures and returns `false`. Public callers declare `alloc sync` plus the task’s effects, such as `io`. Generic helpers that call or forward an owned closure parameter pass its effects to the caller and still account for their own work.
- **Shared reads.** Safe clients also need `Sync` for `par.Shared<T>` payloads, `for_each` and `reduce` contexts, and the input elements of `par.map`. Map inputs must be copyable. Results need only `Send`. The check follows record fields, tuple and enum payloads, optionals, fixed arrays, SDK `Vec` and `Box` elements. Scalars, plain `fn` values, `str.Buf`, `regex.Regex`, `owned_map.OwnedStrMap<V>` and user owning types with `.close()` qualify whenever every field is `Sync` and `close()` does not use `state`. `SharedLock<T>`, `OneShot<T>`, `sync.Chan<T>` and `cell.SyncCell<T>` allow shared access to a `Send` payload. In the [shared channel test](tests/qq/shared_chan.qq), the producer calls `shutdown()` through `jobs.as_ref()`. The consumer drains the queued buffers and updates the total through `lock()` on a `const` view of a `SharedLock`. A nested `Shared<T>` still requires `T` to be `Sync`. `cell.NoSync`, `cell.Cell<T>`, unsynchronized handle primitives (`sync.Mutex`, `sync.Cond`, `sync.Thread`, `par.Future`, `par.Locked`, `par.WriteGuard`), and types whose `close()` uses `state` are excluded from shared reads (`E134`). This structural check does not verify trusted code.
- **One-shot messages.** Clone a `par.OneShot<T>` handle before moving one handle to each thread. A `const` view of the handle rejects `send` and `clone` with `E114`.
- **Thread-bound handles.** Add a field such as `_thread os.ThreadBound` to keep a handle on the thread that owns it. The SDK marker has size zero and alignment one. A user declaration with the same name has no special meaning. A containing type, including `window.Window`, fails recursive `Send` checks with E134 in channels, shared containers and worker arguments, captures or results. Local copies and closure captures still follow the ordinary ownership rules. Create a window on the platform’s required thread. The marker checks transfer only.
- **Interior mutability (`std/cell`).** `cell.NoSync{}` has size zero and alignment one. It stays `Send` but prevents the containing type from satisfying `Sync`. Create a `cell.Cell<T>` with `cell.new(value)`. The cell is move-only and drops its contents automatically. It is `Send` when `T` is `Send` and does not satisfy `Sync`. From a `const *cell.Cell<T>`, call `set`, `replace`, `swap` and, for a copyable `T`, `get`. Pass the cell itself to `cell.into_inner(c)` to take the value. That consumes `c`. These operations preserve the usual borrow and ownership checks.
- **Shared cells.** `cell.SyncCell<T>` is move-only and drops its contents automatically. It meets both `Send` and `Sync` when `T` is `Send`. Creating one with `sync_cell` or getting a raw pointer with `as_ptr` or `as_const_ptr` requires `uses mem` (`E105`). Review the synchronisation at the `trust` boundary and use `qq safety --json` to find its trust sites. Both cell types reject values that contain a pointer or view when they cross a thread boundary (`E134`).
- **Lock guards.** For a local or parameter `sl` of type `par.Locked<T>` or `par.SharedLock<T>` with boolean, integer or floating-point `T`, `*sl.lock().as_mut()` reads the value and releases the guard. In `*sl.lock().as_mut()=next()?`, QQ evaluates the destination once before `next()` and releases the guard after storing or, if `?` exits, without storing. Avoid locking `sl` again on the right-hand side. Saving `p=sl.lock().as_mut()` gives `E122` in safe code. For a saved pointer or compound update, bind `g=sl.lock()` first. With `p=g.as_mut()`, writing through `*p` keeps `g` live but can invalidate sibling views. Using `p` after `g.close()` gives `E130`.
- **Channel ownership.** Calling `send(v)` or `try_send(v)` consumes an owning value even if the call returns `false`. A rejected value closes before the call returns. `shutdown()` stops new sends and leaves queued values available to receive. A successful receive transfers the oldest queued value to the caller. Closing the channel drops each unread owner once. The order of those drops is unspecified.
- `sync.pool_new(n)` returns `sync.Pool!thread`. The handle owns the workers and can move while jobs are queued. Pass `&p` to `sync.par_for` and `std/par` helpers. Scope exit or an explicit `p.close()` drains jobs and joins the workers.

### Memory access and trust

- Bounds checks (`trap 0x05`) on slices, fixed arrays, `Vec[i]`, and `Buf[i]` stay **ON even in `--release`** unless statically proved safe by Pentagons+`tnum`. Pass `--unchecked` to strip them. Allocation sizes `> PTRDIFF_MAX` trap `0x12`.
- **Manual storage.** `std/mem.Uninit<T>` has the size and alignment of `T` and follows its move, `Send` and `Sync` rules. `mem.uninit<T>()` creates an empty slot. `mem.init(v)` creates an initialized slot and `slot.write(v)` writes into existing storage. A slot never runs `T.close()` automatically. Overwriting a live owner leaks it. Track which slots are initialized and use `take()` to move a value out or `drop_in_place()` to destroy it exactly once before reuse. Both operations and the accessors `as_ptr()` and `as_const_ptr()` require `uses mem` or a `trust` block. Reading uninitialized storage is undefined. The interpreter can trap such reads.
- **Strict `mem` & cast whitelist:** single-element `*p` dereference is safe. Raw pointer indexing, `+`/`-`/`+=`/`-=`/`++`/`--`, `.ptr` field access, `load`/`store`/`memcpy`/`memzero`, and `alloc`/`realloc`/`free` require `uses mem` (bitwise/mul/div/shift/unary ops on `*T` are `E116`). Safe `as` casts are strictly whitelisted (`T -> T`, numeric/bool/char scalars, non-owning fieldless `enum -> scalar`, `bytes`/`str`/`[]byte`/`byte[N] -> str`, non-const `byte[N]`/`[]byte -> bytes`, `bytes -> []byte`, non-const `T[N]`/`[]T -> []T`, `*T -> const *T`, `*T -> integer`, `T -> ?T`, `*S -> iface`). `int -> *T`, `int -> enum`, `str -> bytes`, `bytes(str)`, and mismatched slice/pointer/aggregate casts require `uses mem`. If a fieldless enum defines a zero-argument `close()`, converting it to an integer, a float or `bool` would skip cleanup. Both `flag as int` and `int(flag)` fail with `E116`. Identity casts and wrapping the value in `?T` preserve ownership.
- **Standard library structs.** Outside their defining module, most SDK structs require `mem` for non-empty literals, field writes and taking a field’s address through a mutable value (E105). With `r=bytes.reader(input)`, you can read `r.pos` or call `r.u8()`. Both `r.pos=1` and `&r.pos` require `mem`, even if you store the address in a `const *uint`. Through `r const *bytes.Reader`, the address is read-only and needs no `mem`. Plain records such as `time.Dur{ns=1}` allow field writes. Handles such as `fs.File` also require `mem` for `{}` and uninitialized declarations.
- **Encapsulated `trust`.** `trust { ... }` and `trust: stmt` mask only `mem`. `qq sigs` shows `[trust]` or `"trust":true` in JSON. `trust arena { ... }` also marks a function that returns a view into an arena. Look for `[trust arena]` or `"arena":true`. That mark alone does not require `uses alloc`. `mem.Arena.dup` does require `alloc`. The checker keeps its views live across further arena allocations. It invalidates them at `reset()`, `close()` or other mutations it cannot prove preserve them.

### Diagnostics

When you see `E130`, run `qq explain E130` for a possible fix. You can look up any code this way, even offline.

Use `qq check --compact main.qq` for short locations or `qq check --json main.qq` to read them from a tool.

The table covers common diagnostics. See [all diagnostic codes](STABILITY.md#diagnostic-code-permanence-stable-v07) for the full list.

| Code | Cause |
| --- | --- |
| `E014` | Invalid parameter list or a default where defaults are forbidden. |
| `E017` | Multiple statements in an unbraced one-line body, or a colon before a braced function or expression body. |
| `E018` | Invalid struct shorthand, or an empty or non-terminating `else { ... }` guard. |
| `E020` | The parser nesting limit of 512 or the generic specialisation limit was reached. |
| `E102` | Unknown type. |
| `E104` | Undeclared error. |
| `E105` | Check declared effects, dependency permissions and writes to protected fields. Only tests and their private helpers can use mock guards. |
| `E106` | Compound assignment to an undeclared name. |
| `E107` | Unknown enum variant or invalid pattern. |
| `E108` | Unknown name, duplicate field in a struct literal or invalid default. Put required parameters first and use constants for defaults. |
| `E109` | Unknown field or method. Check the receiver type. |
| `E110` | Non-callable value or invalid `with` target. |
| `E111` | Wrong number of arguments. |
| `E112` | Error from a fallible call went unhandled. |
| `E113` | Access to a private declaration or field. |
| `E114` | You can’t write to a read-only value or take a mutable slice of a constant array. Use `const []T` to read it. Access a file-private `sync.Atomic` global through its methods. |
| `E115` | Unknown or excess field in a literal. |
| `E116` | Check types, signs, ranges, return values, cleanup and inference. An enum `match` may be missing a variant or a required `_` arm. |
| `E117` | A type or stack frame exceeds 1 GiB, or a type contains itself by value. |
| `E118` | A name is declared twice or an import makes it ambiguous. Rename the duplicate or qualify the imported name. |
| `E121` | Unknown or duplicate named argument. |
| `E122` | A view, receiver address or `Fn` capture would outlive its source. |
| `E123` | A move or close is invalid on at least one path. Check for use after close, double close or partial cleanup. |
| `E124` | Invalid constant declaration or nonconstant `asm_u32` argument. |
| `E130` | A write, move or close invalidated a view, iterator or pointer. Finish reading it before the change. |
| `E131` | `--warn-leaks` reports a possible leak. Bind the owner to a local before borrowing a field or view. |
| `E132` | Two borrows may overlap and at least one allows writes. Check the arguments and the receiver. |
| `E133` | A non-null `*T`, `iface` or `fn` value needs an initializer, or `Map.entry` cannot initialize the value with zeros. |
| `E134` | Check `Send` for values that cross threads and `Sync` for shared reads. A worker or its cleanup can also be rejected for using `state`. |
| `E135` | Operation forbidden with `--freestanding`. |
| `E136` | `--stack-limit` proof failed or exceeded the configured limit. |

For `E105` on a protected `Vec.len` or `Buf.len`, the note and JSON `mutation` location point to one access in the function or a private helper. Use `.push()` to grow, `.clear()` to reset or `.truncate()` to shorten.

For `E115`, the JSON `suggest` span gives a one-edit correction for an unambiguous field name. It excludes shorthand and fields already supplied.

When the compiler can identify both `E130` locations, `binding` points to the original view declaration, including a loop or conditional header. Reassignment keeps that location. The `mutation` location points to one operation that invalidated the borrow. Look for both in notes, in compact output or as `{file, line, col}` objects in JSON.

## Statements & Expressions

### Literals and formatting

- **Literals** include `1_000_000`, `0xff_00`, `0b1010`, `0o755`, `3.14`, `1e-6`, `'a'`, `'\n'`, `'\0'`, `"\x7fELF"`, `r"raw\str"`, format-checked `f"hi {name} {n:04x} {x}"`, `[1, 2, 3]`, `(a, b)`, `Struct{a=1 b=2}`, `Pt{=y x}`, `mod.Struct{...}`, `{a=1}`.
- **Raw strings** keep backslashes, line breaks and indentation. To include quotes, write `r#"{"x":1}"#`. Choose enough `#` signs at each end so the closing delimiter never appears in the text. In `r##"{"shade":"#321"}"##`, `"#` is part of the text and `"##` ends the string.
- **Formatted strings** accept integer decimal `:d`, octal `:o`, hex `:x` or `:X`, binary `:b` and byte `:c`. Widths 1–64 are minima and include a decimal minus sign. Use `:4d` for spaces or `:04`, `:04d`, `:04o`, `:04x`, `:04X`, `:08b` for zeros. For floats, `:.N` or `:.Nf` prints exactly N places (0–9), rounding the stored binary value to nearest with ties to even. Signed zero keeps its sign. Special values print as `NaN`, `inf` or `-inf`. Use `decimal` for exact base-ten inputs. Simple `buf.push(f"...")` calls append directly. A part that aliases the destination or a later call that could change an earlier part can require an intermediate buffer.
- **Value comparisons.** Compare compatible scalars directly. Binary `==` and `!=` compare records, tuples and fixed arrays of the same type by field or element, including optional fields. Byte views compare by content. Each payload must support equality. Owners, opaque handles, interior mutable values and payload enums require an explicit comparison of the relevant data. Use `== none` or `!= none` for optional presence, even on owners. In memory operations, pointer offsets count bytes and subtracting two pointers yields a signed `int` byte distance.
- **Byte comparisons.** Binary `==`, `!=` and membership compare `str`, `bytes`, `[]byte` and `const []byte` by content. A `Buf` also compares by content, as in `b=="ok"` or `b in "yes","no"`. Comparing two pointers with `&a==&b` checks their addresses. For other slice elements, compare lengths and elements explicitly. In `f(if k in 1,2: x else: y,z)`, both values belong to the condition. In `f(k in 1,2)`, the comma separates call arguments. Use `f(k in (1,2))` to pass one boolean.
- **Formatted arguments.** Formatting borrows a named `Buf`. Nested f-strings and fresh builders such as `str.repeat` are cleaned up after their contents are copied. Pass a formatted literal directly to `puts`, `eputs` or a non-retaining `str` parameter, as in `u.label(f"Count {n}")`. Other arguments, including pointers and owning values, follow the usual borrowing and cleanup rules.
  - The temporary lives through the call and closes on completion or early exit. Direct functions and record methods must neither retain the temporary nor return a view of it. For results other than `void` or an independent scalar, this proof uses summaries of up to 63 explicit parameters. The call can return an owner, as in `fs.open(f"part{n}")?`, or borrow another argument. For example, `choose(tag,src str) str: src` can return the second argument of `choose(f"count {n}",source)`. If the callee may retain the view, bind a buffer for the required lifetime and pass `.as_str()`.
  - A wrapper can call `lookup("hint")` without passing on the temporary view. This exception applies only to a direct call to a free function with no captures and exactly one `str` parameter. The string literal must be explicit, positional or named. An omitted default does not qualify. The checker considers each call separately and counts all effects.
  - With the standard `str.Buf` layout, temporary formatted views can start in 256 bytes of stack storage. Larger values can grow onto the heap. Formatting still requires `alloc`.

### Bindings and assignment

- **Bind / assign:** `x = expr` binds on first use or assigns thereafter. `a, b = pair()`, `x T = expr`, `buf byte[N]`, `x++`, `x--`, `+=`, `-=`, `*=`, `/=`, `%=`, `&=`, `|=`, `^=`, `<<=`, `>>=`, `max=`, `min=`, `??=`.
- **Tuple unpacking.** `a, b = pair()` and `a, b := pair()` evaluate `pair()` once. Each name updates a visible local or parameter of the current function or creates a local in the current block. New locals shadow implicit fields, globals and captures. An existing binding keeps its declared type, including any optional layers. To borrow an array component, bind it first (`data, n = pair()`, then `s str = data`). Unpacking an array directly into a view raises `E116`. Named bindings update from left to right, then discarded owners close from left to right. Assigning to an immutable local or the receiver `self` raises `E116`. `_` discards its component.
- **Assignment order.** For `a[index()]=next()` and `target(p).field=next()`, evaluate the destination once before the right-hand side. This also applies to fields of indexed elements. For `*target()+=value()`, obtain the address first, evaluate `value()`, then read and update the scalar at that address. An early exit from the destination skips the right-hand side. `??=` also skips it when the destination is present. If the right-hand side fails, the assignment skips the store. Earlier side effects remain in effect. For an initialized inline array of owning elements, a successful replacement evaluates the new value before closing the old one.

### Branches and loops

Which page numbers go on the backs of three double-sided sheets? Save this as `pages.qq`.

```qq
main() uses io:
 for page in 1..=6 if page%2==0:
  print_u(page)
```

Run `qq run -t interp pages.qq`. You get `2`, `4` and `6`. The range `1..=6` includes both ends. The filter runs the body only when the page number is even.

Remove the `=` from `1..=6` and run it again. Now you get `2` and `4`. The range `1..6` stops before `6`, so the filter never sees it.

Try adding `page++` just above `print_u(page)`, with the same indentation. Run `qq check pages.qq`. You get `E114` because the loop variable is read-only. Remove that line and check again.

- **Ranges** start at zero when you omit the lower bound. `for i..n:` visits the same values as `for i in 0..n:`. Use `for i..=n:` to include `n`. To start at `a`, write `for i in a..b:` or `for i in a..=b:`. A range evaluates its lower bound once, then its upper bound once.
- **Loop variables** and indices in a `for` loop stay read-only even in closures. Assign the value to a fresh local if you need a mutable copy.
- **Conditions** with `if`, `elif` and `else` can choose which statements to run or which value to use. Repeat with `while cond:`. You can bind a present value with `if x = expr:` or `while x = expr:`.
- **Collection loops** use `for b in s:` to visit elements of arrays, slices, `str`, `bytes`, `Vec<T>`, `Buf` and pointers to `Vec<T>` or `Buf`. Use `for i,b in s if cond:` to filter with the index and element. To visit chunks, write `for part in iter.chunks(data,3):`.
- **Loop control** includes `break` and `continue`. In a `while` condition, range bound, iterable or filter, they target the nearest enclosing loop body. Without one, you get `E119`. Use `return` or `return expr` to leave the function.
- **Matching** works as a statement or expression. Write `match x:` with indented arms or use braces, as in `match x { 0: "zero", _: "other" }`. Patterns include `_`, booleans, integers such as `-1`, inclusive ranges `a..=b`, characters, strings and variants such as `.v`, `E.v` and `.v(a,b)`. The two arms `true` and `false` cover a `bool`.
- **Match arms** in a `match` statement can be empty (`_: {}`). In a braced `match`, group several calls in braces without a colon. For one call, write `0: print_u(x)` or `0 { print_u(x) }`. The braces in `0: { print_u(x) }` form a record literal and give `E116`. In `0: { return }`, they enclose a block.
- **Alternatives** share an arm when you join them with `|`, as in `a|b`. Each must bind the same names with matching types, once per name, in any order. Wildcards `_` may differ across alternatives.
- **Guards:** `cond else tag`, `cond else return expr`, `cond else break`, `cond else continue`, `cond else trap()`, terminating block guards `cond else { ...; return/fail/break/continue/trap()/assert(false) }`, unparenthesized `trust { cond } else ...` / `trust { a } && b` guards, optional unwraps `x = opt else trap()` / `x = opt else { ... }` (terminating or value-returning fallback block), `return opt else <tag|fail|return|break|continue|trap()|{ ... }>`, tail expression-body `opt else ...`, and expression-position `opt else <tag|fail|return|break|continue|trap()|{ ... }>`. (`assert(false)` is recognized as diverging.)
- **Container loops.** For a container with an `iter()` method, `for x in c:` calls it once and reads successive values from `next() ?T` until `none`. With a vector, `for i,x in xs:` binds the index and element. When an iterator yields pairs, the two names bind the pair. For example, `entries.iter()` on an `fs.DirList` returns a `DirIter` whose `next()` returns `?(str,int)`. Use `for name,kind in entries:`. The names borrow the directory listing. Keep `entries` alive until the last use of any saved name.
- **Map keys.** `std/owned_map` provides `OwnedStrMap<V>`. It copies each new key so you can reuse the input buffer. In `for k,v in m:`, the key is a `str` and the value is a `const *V`. Both borrow the map.
- **Iterator sources.** In `for line in str.lines(fs.read_all(path)?):`, the compiler evaluates the buffer producer once and closes the buffer when the loop exits, including on `break`, `return` or an error. This works when the first argument of a direct iterator call borrows a fresh `Buf`, implicitly or through `.as_str()`. Bind the buffer before the loop to keep a view afterwards.
- **Loop filters.** Place an optional `if` after a range or collection and before `inv`, as in `for i..n if i>0: sum+=n/i` or `for i in lo..=hi if keep(i): visit(i)`. The predicate sees the read-only binding and runs once for each candidate. A false result keeps its side effects, skips the body and both invariant checks, and advances to the next candidate. An inclusive range stops at its upper bound even when the filter rejects the largest `uint`. For filtered loops, development builds check `inv` before each accepted body and again on normal completion or `continue`. A `break` or `return` exits before this second check. An unfiltered exclusive range still checks the initial and final loop conditions, even for an empty range.
- **Iteration and sibling fields.** While iterating over `report.lines`, a loop can append to both `report.totals` and `report.counts` directly or through one helper. Mutating a container being iterated by this or an outer loop raises E130 even if a later call writes elsewhere. The checker can distinguish direct `Buf` and `Vec` fields containing numbers, booleans or flat records of those types. A `void` method that only updates scalar fields can tally a flat numeric record by value (`for s in items: add(s)`). To write several buffers, a `void` helper must consist of direct `void` calls on fields of one receiver or pointer parameter, or on their addresses. Other operands must be simple values of the types above or strings, without nested calls or `?`. A `Buf.push` in the helper can also format numbers and booleans directly, as in `totals.push(f"{n}")`, under the same restriction on nested calls and `?`. Each wrapper may forward the same receiver or pointer unchanged in a single call to a private helper. These checks for multiple calls and forwarding exclude helpers with `mem`, `trust` blocks or contracts and do not apply while computing an index.
- **Enum matches.** Every enum variant must be covered in a statement or expression `match`. Use `_` for any remaining variants. Outside the defining module, a match on an `@non_exhaustive` enum must include `_` even when it covers every known variant. Missing coverage gives `E116`.
- **Contextual names:** `use` and `with` can name functions, fields, parameters and locals. The forms `use x = expr`, `f(use p Point)`, `with p` and standalone `with(p)` keep their existing meanings. Write `f(use: Point)` to name the parameter `use`, and `out = with(p)` to call a function. `with[i]` indexes a variable. Write `with [p][0]` to open a field scope on an array element. In a `match` arm, write `{with, n}` or `{use, b=n}` to distinguish a record from a scoped statement.

### Scoped cleanup and operators

- **Scoped cleanup.** See [ownership and cleanup](#ownership-and-cleanup) for when values are dropped. `defer stmt` / `defer: ...`, `use x = expr` (auto-calls `x.close()` on every exit path, including recursive container drop for owning `Vec`/`Buf`), `with expr` (scoped implicit field access), `trust { ... }`, `trust arena { ... }`. `defer` binds names at registration and reads their values at scope exit, in reverse registration order. Given `x=1` and `defer log(x)`, a later `x=2` changes the logged value to 2. A subsequent `x uint=3` creates a distinct local and leaves the deferred value at 2.
- **Operators:** `+ - *` use wrapping two's-complement arithmetic. Integer `/` and `%` trap with `0x10` on division by zero. `INT64_MIN / -1` wraps to `INT64_MIN` and `%` yields `0`. Other operators include shifts `<< >>` with integer counts masked by `& 63`, chained comparisons `lo <= x <= hi`, `x in 1, 2`, checked indexing `s?[i] -> ?T` and slicing `s[a..b]`. Indices, slice bounds and `for` range bounds must be signed or unsigned integers. If `i` is outside the bounds of a sequence, `s[i]` traps by default and `s?[i]` yields `none`. Indexing and slicing evaluate the sequence before the index or bounds. Checked indexing requires a length. It accepts pointers to `Vec` or `Buf` and rejects raw element pointers with `E116`.

## Builtins & Runtime

### Memory and alignment

- **Memory (`mem` / `alloc`):** `load(ptr)`, `store(ptr, val)`, `memzero(ptr, len)` and `memcpy(dst, src, len)` require `mem`. `alloc(n) *byte`, `realloc(p, n) *byte` and `free(p)` require `alloc mem`.
- **Assertions and type queries.** `assert(cond)`, `trap()`, `sizeof(T)`, `alignof(T)`, whitelisted casts `T(x)` / `x as T`.
- **Alignment.** When `a` is a power of two, `align_up(x, a)` rounds `x` up to a multiple of `a`. An aligned `x` stays unchanged. Make sure `x + (a - 1)` fits in `uint`.

### Files, processes and clocks

- **Printing.** `puts(s)`, `eputs(s)`, `print_u(x)`, `print_i(x)`, `print_f(x)`.
- **Descriptors and paths (`io`).** `open_fd(path, flags, mode) int`, `read_fd(fd, buf, n) int` (`io mem`), `write_fd(fd, buf, n) int` (`io mem`), `pread_fd(fd, buf, n, off) int` (`io mem`), `pwrite_fd(fd, buf, n, off) int` (`io mem`), `seek_fd(fd, off, whence) int`, `file_sync(fd, data_only) int`, `truncate_fd(fd, size) int`, `close_fd(fd) int`, `file_size(fd) int`, `file_exists(path) bool`, `remove_file(path) int`, `mkdir(path) int`, `chmod_exec(path) int`, `sys_path_kind(path) int`, `sys_rename(a, b) int`, `sys_rmdir(path) int`, `sys_realpath(path) ?str` (`io alloc`).
- **Process information and control.** `sys_getpid() uint`, `args_len() uint`, `arg(i) str`, `getenv(name) ?str`, `run_proc(ptrs, lens, argc) int` (`io mem`), `cpu_count() uint`, `exit(code)`.
- **Clocks.** `clock_ns() uint` (monotonic), `sys_unix_ms() int` (wall time in milliseconds since the Unix epoch, or `-1` if unavailable, before the epoch or out of range), `sys_clock_ms(boot bool) int` (signed Unix milliseconds when `boot` is false, elapsed milliseconds since boot including suspend otherwise, with `-2^63` reserved for failure).
- **File metadata.** `file_stat(fd uint, out *uint[3]) int` and `path_stat(path str, out *uint[3]) int` require `io`. On success they return zero and write the size in bytes, modification time in Unix seconds and mode. `path_stat` follows symbolic links.
- **Directory entries.** Use `sys_read_dir(path)` for a path or `sys_read_dir(".", fd)` for an open directory descriptor. Both return `?str` and require `io alloc`. Each record starts with a kind byte followed by a NUL-terminated name. File is 1, directory is 2, symbolic link is 3 and other or unknown is 0.
- `open_fd` accepts flag `0` for reading, `1` for writing with creation and truncation, `2` for reading and writing with creation, `3` for appending with creation, `4` for exclusive creation and `5` for reading and writing an existing file without truncation. Other flag values return `-1`. `std/fs.open_rw` wraps flag `5`.

### Threads and network operations

- **Concurrency (`sync` / `mem` / `alloc`):** `atomic_load`, `atomic_store`, `atomic_add`, `atomic_sub`, `atomic_xchg` and `atomic_cas` are 64-bit, sequentially consistent operations that require `sync mem`. `cas` returns the previous value. `sleep_ns(uint)` uses `sync`. Thread and lock operations include `thread_spawn(fn(uint), uint) uint` (`sync mem`), `thread_join(uint) int` (`sync mem`), `mutex_new/free` & `cond_new/free` (`alloc sync mem`), `mutex_lock/unlock` & `cond_wait/signal/broadcast` (`sync mem`).
- **Timed condition waits:** `cond_wait_timeout(cv, mu, timeout_ms) bool` requires `sync mem`. The caller must hold the mutex. It releases the mutex while waiting and reacquires it before returning. The timeout is a relative duration in milliseconds. It returns `false` when the deadline expires. Spurious wakes return `true`, so callers must recheck the predicate. The public `std/sync.Cond.wait_timeout` wrapper uses `sync` and returns `false` for a zero timeout without releasing the mutex. Stage 0 waits for the timeout. The self-hosted interpreter can also wake when another guest thread signals the condition. Interpreter waits longer than ten seconds trap `0x22`. The builtin is unavailable in WebAssembly and freestanding targets.
- **Networking (`net`):** `tcp_listen(host str, port uint) int`, `tcp_local_port(fd int) int`, `tcp_accept(fd int) int`, `tcp_connect(host str, port uint, write_first bool=false, timeout_ms int=0) int`, `fd_set_nonblock(fd int, nb bool) int`, `poll_fds(fds *int, ev *uint, rev *uint, count uint, timeout_ms int) int` (`net mem`). The optional `write_first` hint allows Darwin to begin connecting at the first write. Use it only when writing a nonempty request immediately and waiting for a reply. A descriptor or successful write can precede connection failure. Other TCP implementations may connect eagerly. Arguments evaluate left to right. A positive timeout bounds the eager handshake after synchronous name resolution. Zero leaves the handshake untimed. Values outside 0..=2_147_483_647 return -1. A deferred handshake needs an I/O deadline too. Interrupted finite polls retry with the remaining time.

### Target-specific built-ins

- **ISA, crypto & kernel builtins:** `crc32_u8`, `crc32_u32`, `crc32_u64` (IEEE 802.3), `popcnt`, `clz`, `ctz`, `bswap32`, `bswap64`, `umulh(a uint, b uint) uint` (pure & const-foldable high 64 bits of unsigned 128-bit product), `sys_hash_seed() uint` (per-process OS-seeded hash key derivation without `io` or `mem`), `sys_random(buf *byte, n uint) int` (`io mem`), `sha256_block(st *word, blk const *byte)` (`mem`, FIPS 180-4, allowed under `--freestanding`), and `asm_u32(const word)` (`mmio`, four bytes in little-endian order on direct `aarch64*`/`x86_64*`/`riscv64*`/`riscv32-raw` targets).

## Ecosystem & Package Manager

### Programs and tests

- Executables start at a parameterless `main()`. Read arguments with `os.argc()` and `os.argv(i)`. Return `void` or an integer process status, optionally with an error set. An uncaught error from `main` exits a hosted executable with status 1 and prints `qq error: NAME` to standard error when its name is known. The browser runner logs the same error to the console. An inferred final expression also determines the result type. Write `_=make()` to discard its result and run the usual cleanup. `run` and executable `build` check this signature. Test drivers and library builds use their own entry points.
- **Test guards.** Import `std/mock` and bind `use files=mock.fs_guard()` or `use clock=mock.clock_guard(1234)` inside a test or a private test helper. The filesystem starts empty at `/` with a 64 MiB limit per file. The clock starts at the given Unix millisecond and virtual sleeps advance it immediately. Each guard applies to the calling thread until scope exit. Nested guards restore the previous state, including on early return or error propagation. A production entry or public function that reaches a guard triggers `E105`.
- Guards redirect ordinary file and clock calls through checked SDK helpers. Keep the original effect declarations. Existing host descriptors, child threads, randomness, network calls, subprocesses and external functions still use the host. An open virtual file remains valid across rename or removal and expires with its guard.

### Projects, workspaces and dependencies

- **Projects.** `qq init NAME` creates an app with `src/main.qq`. `qq init --lib NAME` creates a library with `src/lib.qq`. Run package commands from the directory containing `qq.toml`.
- **Workspaces.** Put `members = ["apps/api", "libs/units"]` under `[workspace]` in the root `qq.toml`. Each member has its own manifest. Run `qq sync` from a member or the root to resolve one shared `qq.lock`. Use `qq test --workspace` to run the members and the root package, if present. Each project grants permissions for the dependencies it reaches. `qq test --workspace --affected units.scale` runs each affected test once in its own project, including callers outside the entry file.
- **`qq.toml` & `qq.lock`:** Global content-addressed SHA-256 cache (`$QQ_CACHE` or `~/.qq/pkg/sha256/<hash>/` by default). Supports `path`, `git` (`url`, `rev` with `protocol.ext.allow=never`), and static sparse index registries (`$QQ_REGISTRY`, `file://` or `https://`). Every `qq.lock` entry pins a canonical tree SHA-256 and parser-audited whole-package `uses` + `trust` summary. Imports re-verify cached trees before loading.
- **Dependencies.** `qq add github.com/owner/units@v0.1.0 --json` adds a Git dependency. If its entry is `src/lib.qq`, use `import units/lib` and call its exports through `lib`. GitLab and Codeberg use the same `host/owner/repo@rev` form. An existing local directory takes precedence. A relative path passed to `qq add` starts at the current directory. The saved path starts at the manifest directory. Use `git:URL#rev` for other Git locations or `--as NAME` for a different local name. `qq get` is an alias. `--dry-run` resolves and may fetch packages without writing the manifest or lockfile. `--allow-effects LIST` restricts permitted effects.
- **Test dependencies.** `[dev-deps]` accepts the same declarations as `[deps]`. Both tables contribute to the lock. A test activates only its own project's test dependencies. Dependencies declared solely by another member stay out of the import and native link search.
- **Registry versions.** In `[deps]`, `units = "^1.2.0"` allows compatible releases. Exact versions, `~1.2.0`, `1.2.x`, comparisons such as `>=1.2.0 <2.0.0` and alternatives with `||` are supported. Each name has one version. `qq sync` keeps a compatible pin, otherwise it selects the lowest release satisfying all reachable constraints. If every request for a name is `latest`, a fresh resolution selects the highest stable release. A prerelease needs an explicit bound with the same major, minor and patch. The lock records sparse index requirements separately from the package manifest so cached and fresh resolutions use both.

### Reproducible and offline builds

- **Reproducible installs.** Commit `qq.toml` and `qq.lock` together. Git dependencies record the resolved commit as well as the tree hash. `qq sync` restores the cache and may write the lockfile. `qq sync --locked` requires a matching lockfile. For each dependency it checks `vendor/NAME` first. It checks the shared cache only if that directory is missing. It also compares local files with their recorded hashes. It never fetches or rewrites the lockfile.
- **Local edits.** With `units = { path = "../units" }` in `[deps]`, imports see edits to `units` and its path dependencies immediately. If you change the library, `qq sync --locked` reports `drift:units`. A name reachable only through `qq.lock` uses the verified vendored or cached copy, even if another name points to the same directory. To update a single pin, repeat `qq add ../units`. For shared dependencies or aliases, `qq tidy` resolves the whole graph afresh. Review all changes to `qq.lock`.
- **Offline builds.** `qq vendor` verifies the lock and copies each pinned tree to `vendor/NAME` beside `qq.lock`. Commit these directories with the lock for a checkout without a shared cache. Each vendored tree must match its pin. After a pin changes, move the previous `vendor/NAME` aside, then run `qq sync` and `qq vendor`. Neither command overwrites an existing vendor directory.
- **Missing local folders.** If you copy the app without `../units`, the app and `qq sync --locked` can use `vendor/units` when it matches the lockfile. The shared cache alone can’t replace a missing local folder. Plain `qq sync` still needs `../units`.
- **Inspect dependencies.** `qq list` shows the locked hashes. `qq why NAME` prints a shortest dependency chain from the current package or, at the workspace root, from any member.

### Native inputs and dependency permissions

- **Native libraries.** A `[link]` table accepts arrays such as `libs = ["m"]`, `search = ["lib"]` and `pkg_config = ["sqlite3"]`. Use library names without a file prefix or extension. Relative search paths start at the declaring package. A dependency's explicit search paths must stay inside its own directory. The linker searches the same list of directories for all packages. Give unrelated libraries distinct names. Native builds collect flags from the active dependency graph and accept only library and search flags from `pkg-config --libs`. A dependency that declares link inputs needs the application's `extern` grant.
- **Bundled C.** Use `c_sources = ["src/bridge.c"]` for C files and `include_dirs = ["include"]` for header directories. Paths are relative to the declaring package and must stay inside it. Use `include_dirs = ["."]` for headers at the package root. With C sources, `pkg_config_headers = ["sqlite3"]` adds include directories from `pkg-config --cflags-only-I`. Use `pkg_config` to query the library flags as well. Builds run no package build scripts. See the [SQLite package](examples/sqlite/).
- `qq safety --json` reports link declarations under `native_link` when present. Use `qq safety --tests --json src/db_test.qq` to include `[dev-deps]` and follow calls from tests in the requested files. Audit one project at a time. Neither `qq safety` nor `qq pkg-verify` runs `pkg-config`.
- **Dependency permissions.** Only the application's `qq.toml` can grant `trust`, `mem`, `extern` or `mmio` to a dependency. Under `[allow-unsafe]`, write `units = ["trust", "mem"]` to permit trust blocks and memory effects for `units`. The `trust` grant also permits `@zero_valid` declarations. Check how those types handle cleanup of a zero value. Add `"extern"` for its FFI declarations or `"mmio"` for its memory-mapped I/O operations. Omit a name or use `[]` to deny all four capabilities. Use `["all"]` to grant all four. Each name needs its own grant, including transitive dependencies and aliases of the same package. `--allow-effects` can restrict packages further.
- Package commands check source declarations, trust blocks and explicit memory operations, including unused files. The compiler also checks inferred effects in loaded functions and instantiated templates. An `extern` declaration needs `extern`. Calling it also needs `mem`. On `E105`, inspect the named dependency before adding a grant.
- **Checking a grant.** Run `qq pkg-audit` in the application to list permissions needed by reachable dependency code. The text report can mark grants as missing and still exit successfully. `qq pkg-audit --json` includes the package, capability and source locations under `required_by`. Review the whole dependency before granting access. Package operations can reject declarations in files that the application does not use.

### Package inspection and SDK updates

- **Package inspection and maintenance.** `qq list`, `qq info NAME [--module MODULE]`, `qq pkg-verify`, `qq rm NAME`, `qq tidy` and `qq cache [path|ls|clean]` support `--json`. `qq pkg-verify` checks the manifest against the lockfile and checks local sources, cached tree hashes and declared effects. A project with dependencies needs a lockfile. See [package responses](STABILITY.md#package-manager-json-commands-evolving).
- **SDK updates.** For an [installed SDK](https://qq-lang.com/install/), `qq update --check` reports the installed and available versions. `qq update` installs the latest release. `qq update --version X.Y.Z` selects a specific release. Each accepts `--json`. Builds and tests do not check for updates.

### Library lookups and code inspection

- Browse the [standard library](https://qq-lang.com/library/) or run `qq std --json` to list the modules in your SDK. Try `qq find "little endian"` to find the matching functions. `qq std bytes` lists the module’s signatures. `qq doc --no-deps std/bytes` includes their notes.
- `qq find "csv read row borrow" --json` searches names, signatures and documentation for matching word prefixes. It returns up to 20 public standard-library declarations by default (pass `--all` for every match, and plain text prints a `... (+N more of M)` footer when truncated). Use a function’s `name` and `mod` to check its behavior. For example, `qq ownership Reader.next_row --full --json std/csv` reports in `may_store` that `out` may borrow from `self`.
- `qq doc par` looks for a local path named `par` first. If no local path matches, it opens the SDK module `std/par`. The same rule applies to `qq doc --compact par` and `qq doc --all par`.
- `qq doc --compact std/json std/bytes` lists signatures and effects for both modules. Add `--all` to see every signature.
- `qq doc -b 512 std/fs` prints complete entries in at most 512 bytes. If the last line says `--after K`, add it to the command to get the next page. To search instead, try `qq doc --query "write file" -b 512 std/fs`. Omit `std/fs` to search the SDK.
- For one declaration, keep the `std/` prefix. `qq doc std/html.parse` shows a function’s signature and notes. For a type it also lists public methods. Include the receiver type to look up a method. Try `qq doc std/bytes.Reader.u16_be` to see when the read returns `short`.
- `qq ownership Buf.as_str --json std/str.qq` tells you where the result can borrow from. Here `return_from` includes `self`, so keep the buffer alive while using the view. Add `--full` for the signature, source location, inferred effects, stack estimate and direct allocation counts. Try `qq ownership Encoder.write --full --json std/gzip_enc.qq`. It has the `alloc` effect even though it makes no direct calls to the allocator.
- `qq ownership http.parse_req_buf --json std/http.qq` lists `raw` in `takes_ownership`. The function takes the buffer even when parsing fails. For output arguments, `may_store` identifies which inputs may supply a stored view. The [machine interface](STABILITY.md) describes limits and error replies.
- `qq cost --json std/str.qq` lists checked functions, specializations, lambdas and tests in the string module. Add `--fn str.Buf.as_str` to see just the method that borrows the buffer. You can also select a function from an imported module. Each row includes `inferred_effects`, `frame_est_bytes`, `stack_est_bytes`, `has_indirect_call` and `calls_extern`. Stack estimates use the `--stack-limit` model, omit startup and external frames, and become `null` for recursion or unresolved calls. `alloc_sites` and `realloc_sites` count direct calls to the allocation and reallocation built-ins. One call in a loop can allocate many times. Callees can allocate too.
- If `main.qq` calls a generic `id`, run `qq cost --fn id --json main.qq` to find its checked names. For a call with a `uint`, try `qq ownership 'main.id<uint>' --full --json main.qq`.
- From the root of a qq checkout, run `qq view examples/frames.qq` to see the [frame decoder](examples/frames.qq) in Python syntax. Use `--style js` for JavaScript with types or `--style go` for Go. The views are read-only. Run the original qq file. A `qq |` comment keeps the original source where the reader can't express it.
- `qq view --diff examples/frames.qq` compares the view at `HEAD` with the saved file. Use `qq view --diff old.qq new.qq` to compare two files. Both forms use Git and show only changes visible in the view.
- `qq view --flow frames.decode examples/frames.qq` prints the reachable blocks and source lines the safety checker uses, in Mermaid. Some branches cover paths the program might never take. For a generic, copy a checked name from `qq cost`. `qq map --mermaid --no-std examples/frames.qq` draws static dependencies, including globals and functions passed as values. Use `--module frames` to expand just that module and show its direct dependencies. Neither graph records a run.
- `qq impact` lists functions and tests that depend on a checked function or method in the loaded modules. Qualify ambiguous names with a module or receiver. Each JSON row gives `file`, `line`, `col`, `kind`, `name` and the shortest static dependency `depth`. The graph includes referenced global initializers, function values, interface conversions and compiler-generated helpers. Dynamic targets may be missed and taking a function value may include callers that never invoke it. `--tests` keeps tests only, including imported tests. `--count` prints the filtered count.

### Compare public APIs

Which string must the caller keep alive? Save this function in `provider.qq`.

```qq
pick(primary, alternate str) str: primary
```

The result borrows from `primary`. In Bash, save a snapshot of the public API and compare the file with it.

```sh
qq api-check --snapshot provider.qq > api.json
qq api-check --baseline api.json provider.qq
```

The snapshot matches. Change the word after `:` to `alternate` and run only the second command again. It prints `changed "provider.qq" ownership "pick"` and exits with status 1. The signature stayed the same, but callers now need to keep `alternate` alive while they use the result.

`qq api-check` compares public declarations. For non-generic functions and methods it also checks which inputs a result can borrow from. Keep tests for generic code and for changes in behavior.

### Checks, editors and debugging

- The presets `c`, `t`, `d`, `s`, `m`, `x` and `v` expand to `check --compact`, `test --fail-only`, `test --diff --fail-only`, `sigs --no-deps --lines`, `map --summary`, `context --dense` and `verify --brief`. Signature JSON keeps enum `variants` names and adds payload metadata. Use `x NAME -b N` or `--bytes N` to cap text output at N UTF-8 bytes (minimum 4). JSON and compact diagnostics use one-based lines and UTF-8 byte columns, including `mutation` and `binding` sites. Edit ranges use zero-based byte offsets with an exclusive end. LSP positions use zero-based lines and UTF-16 code units.
- `qq serve [files...]` accepts one UTF-8 request per line (up to 4096 bytes) and emits one JSON object per request until EOF. The [session](STABILITY.md#persistent-qq-serve-protocol-stable-v07) can reuse parsed modules across edits. The next semantic query rechecks the changed program. Send `c`, `safety`, `cost [--fn NAME]` or `ownership NAME [--full]` for the corresponding JSON report. On success `s` and `x NAME [-b N]` return text in `out`. Use `refs NAME [--count]` for direct source references and `impact NAME [--tests] [--count]` for transitive callers. Both return rows or a count in `out`. Send `find TERMS...` to search the standard library independently of project errors. It returns the same rows as `qq find --json` in `out`. Most failures return `ok: false` with `errors` or `err`.
  - Send `complete FILE:LINE:COL [-b N] [--after K]` for completions. Count lines and UTF-8 byte columns from 1. Read rows from `out` and pass `next` as `--after K` for the next page. If the next row or error cannot fit, `{"ok":false,"min":M}` tells you to allow at least `M` bytes.
- `qq check --fix --dry-run --json` emits descending half-open UTF-8 byte edits. Both compilers repair selected `E017` blocks, `E104`, `E105` and `E112`, including an unambiguous function body such as `next(n uint) uint: { return n+1 }`. Missing `mem` effects still need manual review. Ambiguous record literals and `suggest` spans receive no automatic edit. `qq check --fix --atomic` performs in-memory preflight with best-effort multi-file rollback in both compilers. All repair modes use literal paths, even when a read-only check would resolve a missing `std/NAME` through the SDK.
- `qq lsp` uses stdio and advertises incremental text sync with UTF-16 positions. It accepts whole documents and ranged edits. Each range applies to the text left by the previous edit in the same notification. A malformed batch leaves the text and version unchanged.
- The language server provides diagnostics, hover, completion, signature help, Go to Definition, document symbols and formatting. Inlay hints can show inferred local types and function effects. Workspace symbol search includes closed files and uses unsaved text for open files. It can return no results if the workspace exceeds the scan limits of 1 MiB per source file or 8 MiB in total.
- For local files, the server resolves imports and siblings using unsaved edits from open documents. An open SDK file gets standard-library handling only when its canonical path is in the trusted SDK and its contents match the saved file byte for byte. Untitled buffers are single-file. Quick fixes edit only the current open, versioned document. Clients must support code action literals and versioned document changes. Each action uses UTF-16 positions in the current buffer and carries the document version. The editor applies the edits. Select a suggested spelling to replace just the name, including a field after a dot. Ambiguous spellings have no replacement. For E130, editors that support `relatedInformation` can jump from the invalidated use to the write and the view declaration when those locations are known in the same document.
- [tree-sitter-qq](editors/tree-sitter-qq/) provides a grammar and highlighting queries for editors. Use `qq check` for type, borrow and effect diagnostics.
- **Debugging.** `qq run -t interp` prints a stack trace on a trap. Use `qq build -t native -g` to step through qq source in a debugger. With `-g` or `--debug`, `-t c11` emits `#line` directives. The direct `x86_64-linux`, `aarch64-linux` and `riscv64-linux` targets include ELF function symbols with either flag. On `x86_64-linux`, `aarch64-linux` and `riscv64-linux`, a failed check in a debug build prints the reason and up to 64 frames, each with a function name, file name and line number. Bounds checks also show the two values compared.
- **Incremental checks and tests.** `qq check` can reuse a clean result after loading the same sources with the same compiler, imports, permissions and check options. An edit invalidates the previous clean result. If you change a function body in one file outside the standard library and leave declarations unchanged, the checker can reuse work from other modules after validating their dependencies. Diagnostics, timings and reports from `--dead` or `--dead-deps` require a fresh check. `qq test` runs the selected tests each time. With `-t native`, qq links the test driver on every run. On Linux it can reuse object files from eligible bundled C sources. Use `--no-cache` or `QQ_NO_CACHE=1` to bypass the check and object caches.
- Set `QQ_CACHE_DIR` to a private absolute directory for checks and reusable C objects. The default is `$XDG_CACHE_HOME/qq/check_cache` or `$HOME/.cache/qq/check_cache`. A missing cache entry, an unusable directory or an unsupported host falls back to normal compilation. Small inputs can skip caching. `QQ_CACHE` and `qq cache` manage packages separately.

### Command forms

Use `qq help` to list commands and `qq help check` to see the options for `check`. The forms below group related commands.

#### Setup, checks and editors

- `qq -V|--version|version`
- `qq help [COMMAND]`
- `qq init [--lib] <name> [--json]`
- `qq check|c [--fix [--dry-run|--atomic]] [--compact] [--json] [--dead|--dead-deps [--export Name]...] [--library] [--freestanding] [--stack-limit N] [--warn-leaks] [--no-cache] [--no-installed-sdk] [--timings] [files...]`
- `qq explain E### [--json]`
- `qq lint [--fix] [--json] [--export Name]... [files...]`
- `qq fmt [--canon|--pretty|--dense] [--check|-w|--write] [files...]`
- `qq bench [--warmup N] [--runs N] [--json] [-t TARGET] [--cpu=ISA] FILE.qq [-- args...]`
- `qq bench [--warmup N] [--runs N] [--json] -- COMMAND [args...]`
- `qq doctor [--json]`
- `qq refactor rename <file> <byte-offset> <name> [--dry-run|--write] [--json]`
- `qq refactor extract <file> <start> <end> <name> [--dry-run|--write] [--json]`
- `qq serve [files...]`
- `qq lsp`
- `qq dap [--adapter auto|lldb|gdb] [--formatters DIR]`
- `qq update [--check | --version X.Y.Z] [--json]`

`qq check --dead` lists unused functions in your project. Use `--dead-deps` to include dependencies. If a Wasm host calls `draw`, add `--export draw` to either command so the checker treats `draw` as an entry point. Repeat `--export` for each entry point.

`qq fmt greeting.qq` prints the canonical form, with one space per level. Use `--pretty` for four spaces or `--dense` for a compact view.

Try `qq fmt --pretty --check greeting.qq` on [the first program](#a-program-and-a-test). It lists `greeting.qq` and exits with status 1. The file still uses one space. Run `qq fmt --pretty -w greeting.qq` to write the changes. Now the same check prints nothing and exits with status 0. To restore the original style, run `qq fmt --canon -w greeting.qq`.

Run `qq refactor rename greeting.qq 0 doubled` on [the first program](#a-program-and-a-test) to preview a rename. Byte 0 is the `t` in `twice`. You’ll see three edits, one for the definition and one for each call. The test name `"twice four"` stays the same. Add `--write` to apply the edits.

Offsets count UTF-8 bytes from zero. For `extract`, start at the first byte of the expression and stop just past its last byte.

`qq bench greeting.qq` builds the program once with `--release`. Each run includes process startup and output capture. To time an existing command, put it after `--`.

#### Manage dependencies

- `qq add|get SPEC... [--dev] [--dry-run] [--allow-effects LIST] [--json]`
- `qq add|get SPEC --as NAME [--dev] [--dry-run] [--allow-effects LIST] [--json]`
- `qq rm NAME [--dev] [--json]`
- `qq sync [--locked] [--allow-effects LIST] [--json]`
- `qq vendor [--json]`
- `qq tidy [--allow-effects LIST] [--json]`
- `qq list [--json]`
- `qq info NAME [--module MODULE] [--json]`
- `qq why NAME [--json]`
- `qq pkg-verify [--json]`
- `qq pkg-audit [--json]`
- `qq cache [dir|path|ls|clean] [--json]`

If `qq info units` lists `math/scale.*`, run `qq info units --module math/scale` to see the functions. Use the path from the package’s source directory and leave off `.qq`.

#### Inspect source and libraries

- `qq safety [--json] [--tests] [--require-proved] [--deny-extern] [--max-trust N] [files...]`
- `qq cost [--fn NAME] [--json] [files...]`
- `qq profile [--json] [--save PATH] [--allocations|--folded PATH] FILE.qq [-- args...]`
- `qq profile --report PATH [--top N] [--focus TEXT [--callers-in TEXT]] [--folded PATH] [--json]`
- `qq profile --compare BEFORE AFTER [--top N] [--focus TEXT] [--json]`
- `qq sigs|s [--no-deps] [--no-std] [--pub] [--layout] [--lines] [--json] [--timings] [files...]`
- `qq api-check (--snapshot | --baseline file) [--] [files...]`
- `qq sym <Name> [--dense] [--json] [files...]`
- `qq refs <Name> [--count] [--json] [files...]`
- `qq impact <Name> [--tests] [--count] [--json] [files...]`
- `qq ownership <Name> [--full] [--json] [files...]`
- `qq context|x <Name> [--dense] [--limit N|--all] [-b N|--bytes N|--json] [files...]`
- `qq view [--style python|js|go] [--diff [OLD]] FILE`
- `qq view --flow NAME FILE`
- `qq map|m [--summary] [--no-edges] [--no-std] [--dead] [--no-verify] [-m MODULE|--module MODULE] [--lines] [--json|--mermaid] [--timings] [files...]`
- `qq verify|v [--brief] [--root-only] [--no-tests] [--smt-dir dir] [--json] [--timings] [files...]`
- `qq verify|v (--snapshot | --baseline FILE) [--root-only] [--no-tests] [--json] [files...]`
- `qq doc [--html] [--deps|--no-deps] [--no-std] [-o FILE] [files...]`
- `qq doc --compact [--all] <mod...> | qq doc --all <mod...>`
- `qq doc (-b N|--bytes N) [--after K] <mod...>`
- `qq doc --query <terms> [(-b N|--bytes N) [--after K]] [mod...]`
- `qq doc [--compact] std/<mod>.<symbol> [std/<mod>.<symbol>...]`
- `qq guide [std] [mod...]`
- `qq std [mod...] [--all] [--lines] [--json]`
- `qq find [--all] [--json] <terms...>`
- `qq audit [--no-deps] [--no-std] [--summary] [--json] [files...]`
- `qqc ir` (Stage 0 only)

These commands use [the first program](#a-program-and-a-test). If you renamed `twice`, use the new name in both commands.

`qq refs twice --count greeting.qq` prints `2`. Drop `--count` to see both calls, one in `main` and one in the test.

`qq context twice --limit 1 --json greeting.qq` shows one call in `refs`. The field `total_refs` still counts both.

Save `answer() uint ens ret==42: 42` as `answer.qq`. Run `qq verify --snapshot answer.qq > proofs.json`. Change the final `42` to `41`, then run `qq verify --baseline proofs.json --json answer.qq`. The comparison reports the lost proof and exits with status 1. Use the same directory and filters for both runs.

#### Build, run and test

- `qq build [-t TARGET] [-o OUT] [-g|--debug] [--profile] [--strip-traps] [-O0..-O3|-Os|-Oz] [--release] [--cpu=ISA|--cpu=host] [--unchecked] [--freestanding] [--stack-limit N] [--warn-leaks] [--wasm-simd] [--export NAME]... [--emit-header[=out.h]] [--emit-def[=out.def]] [--verify-output] [--receipt PATH|-] [-L DIR] [-l LIB] [--no-installed-sdk] [--timings] [files...]`
- `qq run [-t TARGET] [-g|--debug] [--profile] [--strip-traps] [-O0..-O3|-Os|-Oz] [--release] [--cpu=ISA|--cpu=host] [--unchecked] [--freestanding] [--stack-limit N] [--warn-leaks] [--wasm-simd] [--interleave[=N]] [--strict-borrows] [-L DIR] [-l LIB] [--no-installed-sdk] [--timings] [files...] [-- args...]`
- `qq test|t|d [-t TARGET] [-O0|-O1|-O2|-O3|-Os|-Oz] [-g|--debug] [--timings] [--release] [--cpu=ISA|--cpu=host] [--verify-output] [--wasm-simd] [--unchecked] [--freestanding] [--warn-leaks] [-L DIR] [-l LIB] [--no-cache] [--workspace] [--strict-borrows] [--interleave[=N]] [--affected Name] [--diff] [--trace] [--json] [--fail-only] [-k|--filter substr] [--allow-empty] [paths...]`
- `qq test --doc [-t interp] [--json] [paths...]`
- `qq test [-t native|interp] --coverage [--min-coverage N] [--lcov path] [--json] [paths...]`

Use `qq test --doc` to run `qq test` blocks in documentation comments with the interpreter. A filter that matches no tests already succeeds. `--allow-empty` makes that choice explicit.

`--emit-header` writes a C header for a library. Only `-t dll` accepts `--emit-def`. On C11 and Linux ELF, `--strip-traps` omits trap locations and backtraces. The runtime checks still run.

`--no-installed-sdk` skips the SDK beside the compiler. You can still use `QQ_STD` or a project SDK.

For a native build, `--cpu=host` lets Clang use the features of this x86-64 or ARM64 machine. The result may need instructions another machine lacks. With no `-t`, `--cpu` selects `native`. For `qq bench`, pass it only when building a source file.

With `qq run`, put source files before `--`. Everything after it goes to the program. Save this as `echo.qq`.

```qq
import std/os

main() uses io:
 puts(os.arg_at(1) ?? "none")
```

Run `qq run -t interp echo.qq -- --version`. The program prints `--version`. Run `qq run -t interp echo.qq` and it prints `none`. The program name is at index zero, so `os.arg_at(1)` reads the first argument.

Root tests run by default. `--affected` also runs imported tests reached by `impact --tests`. `-k` filters before test-driver generation.

Run `qq test -t interp --coverage --json greeting.qq` on [the first example](#a-program-and-a-test). The test passes. Why is coverage only 50%? The test calls `twice` directly. In `coverage.uncovered` you’ll find two entries for `main`, one for the function and one for the call to `print_u`.

Add `--min-coverage 51` and run the command again. The test still passes, but the command exits with status 1 because coverage falls short. `coverage.minimum_met` is `false`.

`--coverage` counts function entries, statements, branch outcomes, tagged error sites, match arms and generic instantiations. It uses the hosted C11 driver by default. Pass `-t interp` to use the interpreter. `--min-coverage N` sets a minimum percentage across all measured sites. Use an integer from 0 to 100. `--lcov path` writes function, branch and line hits.

`--trace` instruments `interp` vs `native` or `wasm32` to report the first diverging `file:line`, function, event/value, and recent call context with zero overhead when off, and also runs standalone `main()` files when no tests are present.

## Trusted Base & Threat Model

### Proof results and runtime checks

- `qq verify` classifies obligations for bounds, division, postconditions, assertions and invariants in checked QQ using Pentagons, `tnum` and optional external `QF_BV` SMT solvers. A successful verification can still include `unknown` and `assumed` obligations. Inspect all four counts with `qq verify --json`. It does **not** prove hardware/OS/kernel correctness, full functional equivalence of the backends (tested differentially via `qq d` and 6-path `diff_fuzz.py`), heap exhaustion freedom, constant-time execution, or termination. External solvers require a separate installation. The `cert` field contains a SHA-256 digest.
- `--release` never assumes an unproved `req` when deciding whether to omit a bounds check. Bounds checks (`0x05`) stay on unless proved redundant or disabled with `--unchecked`.
- `--stack-limit <bytes>` (`E136`) sums aligned static stack frames across `__qq_init`, `req`/`ens`/`inv`, `use` `close()`, and call chains. It rejects recursion cycles and indirect `fn`/`iface` calls, while `extern` and builtin frames contribute `0` bytes.
- `qq safety --require-proved` rejects unknown and assumed obligations. It can succeed with no obligations at all. For example, a raw pointer access inside `trust` may have no bounds check to prove. `qq safety --json` lists reachable trust sites for inspection. Use `qq safety --max-trust 0` to reject trust blocks in loaded modules.

### Reviewed code and dependencies

- Lifetime-free safety uses single-function flow plus sparse 64-slot interprocedural write summaries (with merged overflow above 63 parameters). It does not provide full Polonius/RustBelt separation-logic proofs. `extern` `req`/`ens` clauses are trusted axioms (`assumed`).
- The trusted base includes `trust` and `trust arena` blocks, functions with `mem` or `mmio` effects and `extern` calls. See [the source audit](STABILITY.md#qq-audit---json-evolving) for an inventory. See [target limitations](#target-limitations) for unsupported interpreter operations.
- By default, `Map`, `U64Map`, `StrMap`, `OwnedStrMap` and `StrSet` get their hash seeds from `sys_hash_seed()`. For a fresh seed from the OS, use `map.new_random`, `map.u64_new_random`, `map.str_new_random` or `owned_map.new_random`. These calls can fail with `rand`.
- For trusted keys, `std/map` offers deterministic hashing with `new_fast`, `u64_new_fast` and `str_new_fast`. To choose the seeds yourself for an `OwnedStrMap` or a `StrSet`, use `owned_map.new_keyed` or `collections.str_set_keyed`.
- Package cache verification (`qq.lock` SHA-256) defends against tampering of cached trees. Initial unpinned registry fetches trust the registry at resolution time (TOFU), after which the digest is locked. Neither compiler nor stdlib has undergone a formal third-party security audit.
- `qq safety --json` reports load and parse errors without counters. After parsing, `unsafe_blocks` counts `trust` and `trust arena` blocks, `@zero_valid` declarations and each test that directly calls a `mem` or `mmio` builtin outside those blocks. These tests count even without `--tests`. See [the JSON fields](STABILITY.md#qq-safety---json-stable-v07) for effect counts and the `root_` totals for the requested files.
- The report also includes counts of typed memory operations across generic instances, `E131` leak hints, ownership errors and verification results. A disproved obligation sets `ok` to `false`. Even when `ok` is `true`, check `unresolved_obligations` and `assumed`. Check errors skip verification and set `unchecked_operations` and `unresolved_obligations` to `null`.

## Compilers & Targets

Save [the first example](#a-program-and-a-test) as `greeting.qq`. Run `qq run -t interp greeting.qq` to print `42` with the built-in interpreter.

`qq build --release greeting.qq` builds an executable for the default target. Pass `-t` to choose another target. For example, the [WASI target](#webassembly-and-browsers) produces a module you can run with Wasmtime.

The [primary compiler](selfhost/src/) is written in qq and builds itself. It can emit binaries and WebAssembly directly, generate C, build executables and libraries through a C toolchain or run programs in the interpreter.

### Hosted binaries

- **`aarch64`** emits a position-independent Mach-O executable for Apple Silicon and signs it ad hoc. The backend combines adjacent loads and stores, hoists loop invariants and uses NEON for selected byte scans, elementwise operations and widening sums.
- **`aarch64-linux`** emits a static ELF64 executable by default. It uses Linux system calls directly, including `clone` and `futex` for threads. It implements atomics with ARMv8.0 load-exclusive and store-exclusive instructions. It reads `getenv` values from the initial process environment and supports `print_f` and trap codes `0x01..0x1f` without libc.
- **`x86_64-linux`** emits a static ELF64 executable by default. It uses Linux system calls directly, including `clone` and `futex` for threads. The backend can use SSE2 for byte scans, copies, fills, arithmetic and reductions. It checks at runtime for SSE4.2 before using hardware CRC instructions and for SHA-NI (`SSSE3`, `SSE4.1`, `SHA`) before using hardware SHA-256 compression.
- **`x86_64-windows`** — direct standalone Windows x86-64 PE32+ console executable (`kernel32.dll`/`ws2_32.dll`/`bcrypt.dll`, on-demand imports, Win32 `CreateThread`/`WaitForSingleObject`/`CloseHandle`/`SRWLOCK`/`CONDITION_VARIABLE`/`GetActiveProcessorCount` multi-threading, `/`–normalized `fs.real_path`, exact trap codes). It shares the x86-64 optimiser with Linux.
- **`riscv64-linux`** (`rv64-linux`) emits a static ELF64 executable for RV64IMAFD. It uses `ecall` for Linux system calls, `clone` and `futex` for threads and RV64A for atomics. It supports directory reads, path resolution, `getenv`, `print_f` and an affinity-based `cpu_count`.
- **Direct Linux targets.** `aarch64-linux`, `riscv64-linux` and `x86_64-linux` support filesystem operations (including directory listings, canonical paths and atomic rename), subprocesses, TCP, polling, `clone`/`futex` threads and `print_f` without libc. `os.exec` and `os.exec_stderr` search `PATH` for program names without a slash and pass arguments directly. TCP accepts dotted-decimal IPv4 addresses and `localhost` without DNS. An empty listen address binds all IPv4 interfaces. Freestanding `*-raw` targets reject OS runtime calls. RISC-V validation uses emulation. Native RISC-V hardware validation is pending.

### WebAssembly and browsers

- **`wasm32`** emits a WebAssembly binary directly. It imports scalar functions from `env` as needed and exports the `__qq_tbl` table for indirect callbacks.
- **`web` / `wasm-web`** — self-contained zero-npm browser WebAssembly bundle (`<out>/{app.wasm, qq_web.js, index.html}`, bit-for-bit reproducible). It includes a WebGPU WGSL instanced-SDF GPU presenter with automatic Canvas2D fallback, [WebGL2 and Web Audio bindings](examples/web.md), typed per-app state, direct UTF-8 callbacks, and a headless Node.js runner via `qq run -t web`.
- **`wasm32-wasi`** builds a WASI Preview 1 command. It imports only the functions it needs from `wasi_snapshot_preview1`. Build [the first example](#a-program-and-a-test) with `qq build -t wasm32-wasi --release --verify-output -o app.wasm greeting.qq`. `wasmtime app.wasm` prints `42`. The target supports byte streams, integer printing, arguments, environment values, descriptor I/O and metadata, clocks, random bytes, globals, error exits and scalar exports. Open and stat resolve relative paths against the first preopened directory (fd 3). Use `wasmtime run --dir=./data::/ app.wasm` to grant access to `./data`. The host sets file permissions. The CLI supports builds only. Float printing, other path operations, process spawning, PID lookup, threads, networking and external host functions currently give compile-time errors when reachable. Error exits report their numeric tag. Exit codes use the low byte, matching the existing Wasm runner. Wasmtime 52 rejects codes above 125, including the 255 produced by `main() int: -1`. The runtime reserves linear-memory bytes below 4096 for adapter scratch and persistent argument/environment caches.
- **Wasm SIMD.** With `--release` on `web`, `wasm32` or `wasm32-wasi`, `--wasm-simd` permits standard SIMD128 instructions for eligible contiguous `f32` loops. The target engine must support SIMD128. Multiplication and addition retain separate rounding. The compiler can increase global array alignment, so relative addresses of separate globals can change. Traced code uses the scalar path. The default build requires no SIMD.
- **Wasm exports.** Repeat `--export Name` with `qq build -t wasm32`, `-t wasm32-wasi` or `-t web` to expose public, non-generic, non-fallible free functions from the first root module. Each name must be unique and distinct from the runtime exports. A program still needs `main()`. Parameters and results accept integers, booleans and floats. A function may also return void. The host sees `i32` for booleans and integers up to 32 bits, `i64` for 64-bit integers (JavaScript BigInt), and `f32` or `f64` for floats. Narrow inputs use their low bits. Nonzero boolean inputs are true. For raw `wasm32`, call `instance.exports._start()` once to initialize globals and run `main`, or `instance.exports.__qq_init?.()` once for globals alone. A web page can import `ready` from `./qq_web.js` and use `(await ready).instance.exports` after initialization. See the [counter example](examples/README.md#counter).

### Freestanding targets

- **`aarch64-raw`** — flat freestanding raw ARM64 machine code with entry at offset 0. The PL011 UART kernel was verified live under Unicorn.
- **`x86_64-raw`** — flat freestanding raw x86-64 machine code with entry at offset 0, verified live under Unicorn.
- **`riscv64-raw`** (`rv64-raw`) — flat freestanding raw RISC-V 64-bit machine code with entry at offset 0. The NS16550A UART kernel was verified live under Unicorn.
- **`riscv32-raw`** (`rv32-raw`) — flat freestanding raw RISC-V 32-bit (`RV32IM`) MCU machine code (position-independent `auipc+addi`, 64-bit `(a0, a1)` pair ALU and native 32-bit fast paths). The NS16550A CRC-32 kernel in `examples/kernel_rv32.qq` was verified live under Unicorn `UC_MODE_RISCV32`.
- **`thumbv7em-raw`** builds a Cortex-M4 flash image for the Arm MPS2 AN386. You need `--freestanding`, Clang and LLD. Save `main() int: 0` as `main.qq`, then run `qq build -t thumbv7em-raw --freestanding main.qq`. The first two words of `a.bin` hold the initial stack pointer and the reset vector. Add `--stack-limit 4096` to check that thread mode uses at most 4096 bytes of stack. Allow extra space for hardware exception frames.

### Library outputs, C and the interpreter

- **`dylib` / `so` / `staticlib` / `dll`** — native C-ABI libraries: shared libraries (`lib<stem>.dylib` / `lib<stem>.so`), reproducible static archives (`-t staticlib` → `lib<stem>.a` with symbol isolation so multiple `qq` archives link into one executable with 0 duplicate symbols), and Windows DLLs (`-t dll` → `<stem>.dll` + `QQ_API`/`QQ_EXPORT` + `DllMain` + `--emit-def[=path]` `.def` export table), all with C11/C++11 ABI header (`--emit-header[=path]` / `--header <path>`), `-fvisibility=hidden` default-export wrappers, `__attribute__((constructor))` / `DllMain` runtime initialization, `_Static_assert` layout checks, macOS `@rpath` + `-Wl,-reproducible` / Linux `-Wl,-soname`, callable from C, C++, and Python `ctypes` without requiring `main()`
- **`c11`** writes C source without invoking Clang. For example, `qq build -t c11 greeting.qq` writes `a.c`. The generated code uses system headers and compiler extensions.
- **`native`** compiles that C source with Clang and links an executable for the host. The driver passes `-std=c11 -fno-strict-aliasing -ffp-contract=off` and suppresses incompatible pointer diagnostics with `-Wno-incompatible-pointer-types` and `-Wno-incompatible-pointer-types-discards-qualifiers`. By default, `qq build -t native` uses `-O2`, or `-O3` with `--release`.
- **`interp`** runs the reference interpreter used by `qq d` and `qq test --diff`. CLI runs and tests can access host files, the network and processes. The interpreter checks memory accesses and detects data races (`0x25`), deadlocks (`0x26`) and uninitialised reads (`0x28`). Use `--interleave[=N]` to vary thread schedules and `--strict-borrows` or `QQ_STRICT_BORROWS=1` to check pointer aliasing and provenance (`0x27`).

### Verifying output

`--verify-output` checks machine code on supported targets. For raw images, it accepts `aarch64-raw`, `riscv32-raw` and `thumbv7em-raw`. On these three targets, `--stack-limit` also runs the verifier.

For WebAssembly, qq checks the module structure. The engine still validates the module when it loads it.

`--receipt -` prints a JSON record of the output. In the receipt, `backend_verified` says whether the compiler ran the verifier. For `web` and `wasm-web`, the digest covers `app.wasm`.

For `qq test --verify-output`, choose a direct native target you can run. With Node.js, you can also use `-t wasm32` or `-t web`. Run documentation tests and tracing separately.

### Bootstrap compiler

You can run `target/release/qqc check greeting.qq` before you build `bin/qq`. The [Stage 0 compiler](src/) checks types, effects and ownership. It uses Rust 2024 with no external crates.

On its own, `qqc` handles `init`, `check`, `sigs`, `ir`, C output (`c11`), native builds (`native`) and the interpreter (`interp`). You can also run tests with `native` or `interp`.

When `build` or `run` sees one of these targets, `qqc` passes the command to `bin/qq`. See `qq help run` for the subset you can run.

- [Hosted binaries](#hosted-binaries) for `aarch64`, `aarch64-linux`, `x86_64-linux`, `x86_64-windows` and `riscv64-linux`
- [WebAssembly and browsers](#webassembly-and-browsers) with `wasm32`, `wasm32-wasi` and `web` (`wasm-web`)
- [Freestanding images](#freestanding-targets) for `aarch64-raw`, `x86_64-raw`, `riscv64-raw`, `riscv32-raw` and `thumbv7em-raw`
- [Libraries](#library-outputs-c-and-the-interpreter) with `dylib`, `so`, `dll` and `staticlib`

Some options also need `bin/qq`. For example, `qqc run -t interp greeting.qq` prints `42` on its own. Add `--strict-borrows` and `qqc` passes the command to `bin/qq`.

Package commands, single-letter aliases and tools such as `api-check`, `fmt`, `doc` and `lsp` use `bin/qq` too. See the [dispatch rules](src/cli/delegate.rs) and [test options](src/cli/test.rs).

### Target limitations

- **Inline instructions.** Direct ARM64, x86-64 and RISC-V targets emit the four bytes of `asm_u32` in little-endian order. The target determines how they are decoded. On `wasm32`, `web` and `wasm-web`, executing `asm_u32` traps with `0x1f`. A `wasm32-wasi` build rejects reachable calls to `asm_u32`. C11 output contains a `#error` for the C compiler.
- **C library calls.** On `x86_64-linux` and `aarch64-linux`, declare the function with `extern` and name its shared library with `-l` or `[link] libs`. Use `-L` or `[link] search` to tell the compiler where to look. `x86_64-windows` accepts the same options for DLLs. The system must still be able to find the library at run time.
- **Linking limits.** On macOS, `-t aarch64` accepts `-l` and `[link] libs`. For example, `-lseats` looks for `libseats.dylib` beside the executable. Use `-t native` for custom search paths on macOS, bundled C sources or `pkg-config`. The `riscv64-linux` and freestanding targets reject arbitrary C `extern` calls.
- **Windows runtime.** `x86_64-windows` uses Winsock for IPv4 hostname lookup and supports `print_f`, real native `kernel32.dll` OS threads/SRWLOCK/CONDITION_VARIABLE (`std/sync` + `std/par`), OS-authenticated `GetModuleFileNameA` `argv(0)` resolution, stdio-inheriting `CreateProcessA`, and ANSI path/arg APIs.
- **WebAssembly threads and host calls.** `wasm32`, `web` and `wasm-web` run on one thread and support 64-bit atomics. `thread_spawn` returns zero, so `par.go` and `par.go_void` release the argument and return `!thread`. Joining a thread, waiting on a condition variable, sleeping, TCP and polling trap with `0x1f`. A `wasm32-wasi` build rejects reachable calls to these operations, including `thread_spawn`.
- **Interpreter.** When execution reaches an `extern` call or `asm_u32`, `qq run -t interp` reports an unsupported operation and exits with status 2. `qq test -t interp` skips that test. A test that takes another branch can still pass.
- **Bootstrap interpreter.** For an `extern` call, `qqc run -t interp` asks for `-t native` and exits with status 2. Executing `asm_u32`, `thread_spawn`, `thread_join` or `cond_wait` traps with `0x1f`. For example, `par.go` calls `thread_spawn`.
- **Bootstrap tests.** `qqc test -t interp` checks for `extern` calls, `thread_spawn`, `thread_join` and `cond_wait` before running a test. It can skip the test as `requires native` even if the test would take another branch. Run it with `qqc test -t native`. An `asm_u32` trap fails the test.
- **Interpreter support.** On supported hosts, `sys_reactor` can create a wake handle and shut down the write side of a socket. Other operations return `-3`. Signal installation and retrieval are stubs. The compiler resolves `comptime_error` at compile time.
- **Hardware instructions.** In generated C, the C compiler selects the Arm implementations of `crc32*` and `sha256_block` using `__ARM_FEATURE_CRC32` and `__ARM_FEATURE_SHA2`. On x86-64, generated code can check CPU features at runtime. Software fallbacks are available for both operations.
