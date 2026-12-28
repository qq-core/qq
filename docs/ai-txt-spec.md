# Agent documentation for qq libraries

Give consumers a short task index, the few rules they need to use the library, and examples they can run. Leave declarations in source and use compiler output to look them up.

## `llms.txt` points to the right file

Put `llms.txt` at the library repository root. Keep it to 30 lines and 1,500 UTF-8 bytes. Name the package, its version, the compiler version you tested, and the import prefix. Link to `ai.txt` first. Add one link per common task and say what the reader will find there.

```markdown
# <package>

<One sentence about package version X.Y.Z. Tested with qq A.B.C.>

Start with [ai.txt](ai.txt) for imports, ownership rules and checked examples. Consumers import `<package>/<module>`.

After `qq sync` in a consumer, look for `sigs` in `qq info --json <package>`. With a package checkout, use `qq doc --compact --all <path-to-module.qq>`.

## Tasks

- [<Do a specific task>](docs/task.md)
```

## `ai.txt` describes how to use the library

Put `ai.txt` beside `llms.txt`. Keep it to 250 lines and 10 KB (10,000 UTF-8 bytes). The cap bounds the download size. How much a tool displays at once depends on the reader.

- State the package and tested compiler versions, the consumer import prefix, the effects callers need, and any unsafe grants they must configure.
- Give each public module one line. Group generated families by task and describe their naming rule. Link longer walkthroughs from `llms.txt`.
- Explain rules a signature cannot show. Say when a borrow expires, what consumes an owner, what a callback may do, and which defaults change behaviour. Keep at most 15 of these notes and put the common mistakes first.
- Include short recipes for common tasks, especially calls that combine modules. Use the same imports a separate application uses. Put the work inside a regular typed function and call it from a test that asserts the result.
- Use compiler output for declarations. If your supported compiler omits a detail consumers need, generate just that detail from the package and remove the duplicate when the compiler can show it.

## Look up declarations with qq 0.8.21

With a package checkout, pass an explicit source path to `qq doc --compact --all`. From a consumer that declares the dependency, run `qq sync` before `qq info --json <package>`. When present, `sigs` is a flat list of signatures. A package that exports only a constant can omit `sigs` entirely.

For a dependency, `qq doc` needs the source path. A name such as `select_view/lib` in the example below is an import path. Passing it to `qq doc` from the consumer makes qq look for a file there. `qq info` has no `--module` filter in this release.

## Check the recipes before publishing

Test the recipes from a separate consumer. Record the dependency in `qq.lock` and pin the checkout for a path dependency. On later runs, use `qq sync --locked` to catch changes before testing. Keep each recipe in a typed function and call it from a named test. Assert behaviour that would change if the example were wrong.

For source documentation, attach a fence marked `qq test` to a declaration. `qq check` checks the surrounding source. Run `qq test --doc --json -t interp --strict-borrows` on the file to check and execute the examples inside the comments.

For a Markdown recipe, copy its contents into a separate `.qq` file in the consumer. Run `qq check` and the same test command without `--doc`. In both cases compare `total` with the number of named tests you expect and require every case to pass. One fence can contain two tests. A command that finds no tests can still exit successfully.

### A local example

Create a package and a separate consumer in sibling directories. Save this as `select_view/qq.toml`.

```toml
name = "select_view"
version = "1.0.0"
entry = "src/lib.qq"
```

Save this as `select_view/src/lib.qq`.

```qq
pick(primary, fallback str) str:
 if primary == "": return fallback
 primary
```

Save this as `client/qq.toml`.

```toml
name = "view_client"
version = "1.0.0"
entry = "src/main.qq"

[deps]
select_view = { path = "../select_view" }
```

Save this as `client/src/main.qq`.

````qq
/// Picks a label in a separate consumer.
/// ```qq test
/// import select_view/lib as select
///
/// label(given str) str: select.pick(given, "untitled")
///
/// test "label uses the fallback only for empty input":
///  assert(label("draft") == "draft")
///  assert(label("") == "untitled")
/// ```
main() int: 0
````

Run these commands from `client`. The final command should report one case, one pass and zero failures.

```sh
qq sync
qq doc --compact --all ../select_view/src/lib.qq
qq info --json select_view
qq check --no-cache src/main.qq
qq test --doc --json -t interp --strict-borrows src/main.qq
```

Try changing `select.pick` to `select.unknown` in the comment. Run the last two commands again. The first still passes. The second reports `E108` because the example calls a function the package doesn't export. Restore `select.pick` and check that `total` and `passed` are both 1.

## What informed this format

Five builders each tried a different set of documentation for one task using qqcord 0.2.1 and qq 0.8.20. All five outputs passed the corrected acceptance suite. Three builders each saw one false failure before a test bug was fixed. The transcript audit detected no direct dependency or standard library source reads under the paths it recognised. Guides linked by task had the lowest recorded token total, which included cache reads. Builders reported that short examples helped.

Three diagnostic codes accounted for 140 of 201 recorded diagnostic matches (50 `E134` for thread transfer, 51 `E130` for borrowing and 39 `E114` for read-only access). Those counts do not identify the edits that caused them. One output still reported an unresolved root obligation. There was one builder per format, and the format on this page was not itself tested in that comparison.
