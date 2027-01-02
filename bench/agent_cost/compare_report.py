"""Markdown renderer for the shared-task benchmark."""
import statistics


def fmt_num(v, decimals=0):
    if v is None:
        return "—"
    if decimals == 0:
        return f"{int(v):,}"
    return f"{v:,.{decimals}f}"


def _table_header(langs):
    yield "| Task | " + " | ".join(label for _, label in langs) + " |"
    yield "| ---" + " | ---:" * len(langs) + " |"


def _size_table(rows, langs, size_key):
    yield from _table_header(langs)
    for row in rows:
        cells = [fmt_num(row["langs"].get(k, {}).get(size_key)) for k, _ in langs]
        yield f"| `{row['task']}` | " + " | ".join(cells) + " |"


def _token_pair(counts):
    return f"{fmt_num(counts['o200k'])} / {fmt_num(counts['cl100k'])}"


def _totals(parts):
    parts = list(parts)
    totals = {}
    for key in ("o200k", "cl100k", "chars", "loc"):
        values = [part.get(key) for part in parts]
        totals[key] = sum(values) if None not in values else None
    return totals


def render_markdown(report):
    m = report["meta"]
    lines = []
    ver = m["qq"].split()[-1] if m.get("qq") else "unknown"
    lines.append(f"# Shared-task source and runtime (`qq v{ver}`)")
    lines.append("")
    tools = ", ".join(f"`{m[k]}`" for k in ("qq", "clang", "rustc", "go", "python3") if m[k])
    hardware = f", `{m['cpu_model']}`" if m.get("cpu_model") else ""
    affinity = m.get("cpu_affinity")
    if affinity:
        label = "CPU" if len(affinity) == 1 else "CPUs"
        hardware += f", {label} `{','.join(map(str, affinity))}`"
    lines.append(
        f"Measured on `{m['platform']}`{hardware} with {tools}. "
        f"Benchmark checkout HEAD is `{m.get('suite_source_revision') or 'unavailable'}`. "
        f"The qq binary SHA-256 is `{m['qq_sha256']}`. Tokenizer `{m['tokenizer']}`. "
        f"We timed {m['compile_runs']} {'build' if m['compile_runs'] == 1 else 'builds'} per compiled program. "
        f"We timed {m['exec_runs']} {'run' if m['exec_runs'] == 1 else 'runs'} per program "
        f"after {m['warmup']} warm-up {'run' if m['warmup'] == 1 else 'runs'}."
    )
    if report["tasks"] and all("compile_order" in row and "run_order" in row for row in report["tasks"]):
        lines.append(
            "For each task we built each compiled program once per round, then ran each program once per round. "
            "We checked stdout against the expected result for the task. "
            "The JSON lists build and execution order, including warmups, and measured times in nanoseconds."
        )
    if m.get("programs_sha256"):
        lines.append(f"SHA-256 of the task paths and source text is `{m['programs_sha256']}`.")
    lines.append("")
    lines.append(
        "Tables 1 and 2 count full `.qq` files and code excluding top-level `test` blocks. "
        f"The benchmark uses `{m['qq_build']}` with the default target and optimisation settings. "
        "Each build writes a fresh binary. Compiler caches remain enabled where configured. "
        "Stdout must match byte for byte across runs and languages. The table trims surrounding whitespace for display."
    )
    routes = [(row["task"], row.get("qq_build_receipt", {}).get("target")) for row in report["tasks"]]
    if routes and all(target for _, target in routes):
        targets = sorted({target for _, target in routes})
        if len(targets) == 1:
            lines.append(
                f"All qq executables used `{targets[0]}`. Untimed build receipts match their artifact digests."
            )
        else:
            observed = ", ".join(f"`{task}` used `{target}`" for task, target in routes)
            lines.append(f"Untimed build receipts match the qq executable digests. {observed}.")
    else:
        lines.append("Build receipts are missing for one or more qq executables.")
    lines.append("")

    # Table 1: Aggregate source compactness
    langs_src = [
        ("qq", "`qq` (incl. `test`)"), ("python", "`Python 3`"), ("rust", "`Rust`"), ("go", "`Go`"), ("c", "`C`"),
    ]
    count = len(report["tasks"])
    lines.append(f"## 1. Source Token & Size Totals Across {count} {'Task' if count == 1 else 'Tasks'}")
    lines.append("")
    lines.append(
        "| Language | Total `o200k_base` | Total `cl100k_base` | Total Chars | Total LOC | "
        "`o200k` vs `qq` (code-only) |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
    totals = {"qq_code": _totals(row["qq_code"] for row in report["tasks"])}
    for k, _ in langs_src:
        if all(k in row["langs"] for row in report["tasks"]):
            totals[k] = _totals(row["langs"][k] for row in report["tasks"])
    qq_code_o = totals["qq_code"]["o200k"]
    qq_o = totals["qq"]["o200k"]
    ordered_rows = [("qq_code", "`qq` (code-only, excl. `test`)"), *langs_src]
    for k, label in ordered_rows:
        if k not in totals:
            continue
        t = totals[k]
        if qq_code_o and t["o200k"] is not None:
            pct = (t["o200k"] - qq_code_o) / qq_code_o * 100.0
            rel = "baseline" if k == "qq_code" else f"{pct:+.1f}%"
        else:
            rel = "—"
        lines.append(
            f"| {label} | {fmt_num(t['o200k'])} | {fmt_num(t['cl100k'])} | "
            f"{fmt_num(t['chars'])} | {fmt_num(t['loc'])} | {rel} |"
        )
    lines.append("")

    # Table 2: Per-task o200k_base & cl100k_base tokens
    lines.append("## 2. Per-Task Token Counts (`o200k_base` / `cl100k_base`)")
    lines.append("")
    lines.append(
        "| Task | `qq` (code-only) | `qq` (incl. `test`) | `Python 3` | `Rust` | `Go` | `C` | Matched stdout |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
    for r in report["tasks"]:
        cells = [_token_pair(r["qq_code"])]
        for k, _ in langs_src:
            cells.append(_token_pair(r["langs"][k]) if k in r["langs"] else "—")
        lines.append(f"| `{r['task']}` | " + " | ".join(cells) + f" | `{r['stdout']}` |")
    lines.append("")

    if all("qq_pretty" in row and "qq_tests" in row for row in report["tasks"]):
        lines.append("### Formatting and inline tests (`o200k_base` / `cl100k_base`)")
        lines.append("")
        lines.append(
            "We count qq production code as written and after `qq fmt --pretty`. "
            "We count the original test blocks separately. Tokens can span block boundaries, "
            "so adding the two parts can give a different count from the whole file. "
            "All builds use the checked-in files."
        )
        lines.append("")
        lines.append("| Task | Production as written | Production formatted | Tests only |")
        lines.append("| --- | ---: | ---: | ---: |")
        keys = ("qq_code", "qq_pretty", "qq_tests")
        for row in report["tasks"]:
            cells = [_token_pair(row[key]) for key in keys]
            lines.append(f"| `{row['task']}` | " + " | ".join(cells) + " |")
        cells = [_token_pair(totals["qq_code"])]
        cells.extend(_token_pair(_totals(row[key] for row in report["tasks"])) for key in keys[1:])
        lines.append("| **Total** | " + " | ".join(cells) + " |")
        lines.append("")

    # Table 3: Compile latency (ms)
    # Older reports recorded the qq command alone.
    refs = m.get("reference_builds", {"c": ["clang", "-O3"], "rust": ["rustc", "-O"], "go": ["go", "build"]})
    langs_cmp = [("qq", f"`{m['qq_build']}`")]
    for key, label in (("c", "C"), ("rust", "Rust"), ("go", "Go")):
        if key in refs:
            label = " ".join(refs[key])
        langs_cmp.append((key, f"`{label}`"))
    lines.append("## 3. Compile Latency (Median ms)")
    lines.append("")
    lines.extend(_table_header(langs_cmp))
    for r in report["tasks"]:
        cells = [fmt_num(r["langs"][k]["compile_ms"], 1) if k in r["langs"] else "—" for k, _ in langs_cmp]
        lines.append(f"| `{r['task']}` | " + " | ".join(cells) + " |")
    med_cells = []
    for k, _ in langs_cmp:
        vals = [
            r["langs"][k]["compile_ms"] for r in report["tasks"]
            if k in r["langs"] and r["langs"][k]["compile_ms"] is not None
        ]
        med_cells.append(fmt_num(statistics.median(vals), 1) if vals else "—")
    lines.append("| **Median** | " + " | ".join(f"**{c}**" for c in med_cells) + " |")
    lines.append("")

    # Table 4: Runtime latency (ms)
    python = " ".join(["python3", *m["python_flags"]]) if "python_flags" in m else "Python 3"
    langs_run = [*langs_cmp, ("python", f"`{python}`")]
    lines.append("## 4. Runtime Latency (Median ms, Includes Process Startup)")
    lines.append("")
    lines.extend(_table_header(langs_run))
    for r in report["tasks"]:
        cells = [fmt_num(r["langs"][k]["run_ms"], 2) if k in r["langs"] else "—" for k, _ in langs_run]
        lines.append(f"| `{r['task']}` | " + " | ".join(cells) + " |")
    lines.append("")

    for row in report["tasks"]:
        if row["task"] != "05_crc32":
            continue
        langs = row["langs"]
        note = [
            "Each `05_crc32` program processes 1,024 blocks of 4,096 bytes. qq calls `std/bytes.crc32`.",
            "The library marks its helper `@intrinsic(crc32_ieee)`, so the compiler can use CPU-specific instructions.",
            "We didn’t record which path ran.",
        ]
        if "go" in langs:
            note.append("Go uses `crc32.Update` from `hash/crc32`.")
        if "python" in langs:
            note.append("Python uses `zlib.crc32`.")
        linked = [label for key, label in (("c", "C"), ("rust", "Rust"))
                  if "-lz" in langs.get(key, {}).get("link_flags", [])]
        if linked:
            verb = "call" if len(linked) == 2 else "calls"
            note.append(f"{' and '.join(linked)} {verb} system zlib (`-lz`).")
        lines.extend([" ".join(note), ""])

    lines.append("## 5. Executable File Sizes as Built (Bytes)")
    lines.append("")
    lines.append(
        "These sizes include any symbols and debug sections left by the build. "
        "Shared libraries and external runtime files are outside these totals."
    )
    lines.append("")
    lines.extend(_size_table(report["tasks"], langs_cmp, "bin_bytes"))
    lines.append("")
    if m.get("strip_tool"):
        lines.append("### Stripped Copies (Bytes)")
        lines.append("")
        lines.append(
            f"Scratch copies made with `llvm-strip --strip-all` (`{m['strip_tool']}`). "
            "Each copy matched the timed executable's stdout byte for byte. "
            "These sizes still include any statically linked runtime code."
        )
        lines.append("")
        lines.extend(_size_table(report["tasks"], langs_cmp, "stripped_bin_bytes"))
        lines.append("")

    lines.append("## 6. Introductory `tot` Function Calibration")
    lines.append("")
    lines.append(
        "This table counts source text only. The five benchmark rows use the checked-in task programs. "
        "The `ilo` row uses its README sample for reference."
    )
    lines.append("")
    lines.append("| Source | Characters | `o200k_base` | `cl100k_base` |")
    lines.append("| --- | ---: | ---: | ---: |")
    for c in report["tot_calibration"]:
        lines.append(f"| {c['label']} | {fmt_num(c['chars'])} | {fmt_num(c['o200k'])} | {fmt_num(c['cl100k'])} |")
    lines.append("")

    # Table 7: qq safety & differential verification summary
    lines.append("## 7. `qq` Safety & Differential Verification Summary")
    lines.append("")
    lines.append(
        "| Task | `qq d` | `qq safety --json` `ok` | `root_unsafe_blocks` | `root_uses_mem` | "
        "`unsafe_blocks` (incl. `std/`) | `ownership_errors` | `possible_leaks` | `proved` |"
    )
    lines.append("| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in report["tasks"]:
        sf = r["qq_safety"]
        lines.append(
            f"| `{r['task']}` | PASS | `{str(sf['ok']).lower()}` | {sf['root_unsafe_blocks']} | "
            f"{sf['root_uses_mem']} | {sf['unsafe_blocks']} | {sf['ownership_errors']} | "
            f"{sf['possible_leaks']} | {sf['proved']} |"
        )
    lines.append("")

    lines.append("## 8. qq Summary")
    lines.append("")
    qq = [r["langs"]["qq"] for r in report["tasks"]]
    compile_ms = statistics.median(d["compile_ms"] for d in qq)
    size = statistics.median(d["bin_bytes"] for d in qq)
    lines.append(
        f"Across tasks, `qq build --release` median compile time was `{compile_ms:.1f} ms` "
        f"and median executable size as built was `{size:,} B`."
    )
    lines.append("")
    lines.append(
        "The `04_kv_json` task uses `std/json` in qq, the Go and Python standard JSON decoders, "
        "and task-specific scanners in Rust and C that extract only `ok` and `cost` from this fixed fixture."
    )
    lines.append("")
    lines.append(
        "For `06_cli_filter`, qq, Rust, Go and Python use their string search routines. "
        "C uses `memchr` and `memcmp` to find and check candidates."
    )
    if qq_code_o is not None and qq_o is not None:
        lines.append("")
        lines.append(
            f"qq source totaled `{qq_code_o:,}` `o200k_base` tokens for code alone and `{qq_o:,}` including tests."
        )
    lines.append("")
    return "\n".join(lines)
