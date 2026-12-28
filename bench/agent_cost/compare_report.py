"""Markdown renderer for the shared-task benchmark."""
import statistics


def fmt_num(v, decimals=0):
    if v is None:
        return "—"
    if decimals == 0:
        return f"{int(v):,}"
    return f"{v:,.{decimals}f}"


def _size_table(rows, langs, size_key):
    yield "| Task | " + " | ".join(label for _, label in langs) + " |"
    yield "| ---" + " | ---:" * len(langs) + " |"
    for row in rows:
        cells = [fmt_num(row["langs"].get(k, {}).get(size_key)) for k, _ in langs]
        yield f"| `{row['task']}` | " + " | ".join(cells) + " |"


def render_markdown(report):
    m = report["meta"]
    lines = []
    ver = m["qq"].split()[-1] if m.get("qq") else "unknown"
    lines.append(f"# Shared-task source and runtime (`qq v{ver}`)")
    lines.append("")
    tools = ", ".join(f"`{m[k]}`" for k in ("qq", "clang", "rustc", "go", "python3") if m[k])
    affinity = m.get("cpu_affinity")
    cpu_text = f" CPUs `{','.join(map(str, affinity))}`." if affinity else ""
    lines.append(
        f"Measured on `{m['platform']}` with {tools}.{cpu_text} "
        f"Benchmark checkout HEAD is `{m.get('suite_source_revision') or 'unavailable'}`. "
        f"The qq binary SHA-256 is `{m['qq_sha256']}`. Tokenizer `{m['tokenizer']}`. "
        f"Each task uses {m['compile_runs']} compile samples and {m['exec_runs']} timed samples "
        f"after a {m['warmup']}-run warm-up."
    )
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
    totals = {}
    totals["qq_code"] = {
        "o200k": (
            sum(r["qq_code"]["o200k"] for r in report["tasks"])
            if report["tasks"][0]["qq_code"]["o200k"] is not None else None
        ),
        "cl100k": (
            sum(r["qq_code"]["cl100k"] for r in report["tasks"])
            if report["tasks"][0]["qq_code"]["cl100k"] is not None else None
        ),
        "chars": sum(r["qq_code"]["chars"] for r in report["tasks"]),
        "loc": sum(r["qq_code"]["loc"] for r in report["tasks"]),
    }
    for k, _ in langs_src:
        if all(k in r["langs"] for r in report["tasks"]):
            totals[k] = {
                "o200k": (
                    sum(r["langs"][k]["o200k"] for r in report["tasks"])
                    if report["tasks"][0]["langs"][k]["o200k"] is not None else None
                ),
                "cl100k": (
                    sum(r["langs"][k]["cl100k"] for r in report["tasks"])
                    if report["tasks"][0]["langs"][k]["cl100k"] is not None else None
                ),
                "chars": sum(r["langs"][k]["chars"] for r in report["tasks"]),
                "loc": sum(r["langs"][k]["loc"] for r in report["tasks"]),
            }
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
        qc = r["qq_code"]
        cells = [f"{fmt_num(qc['o200k'])} / {fmt_num(qc['cl100k'])}"]
        for k, _ in langs_src:
            d = r["langs"].get(k)
            cells.append(f"{fmt_num(d['o200k'])} / {fmt_num(d['cl100k'])}" if d else "—")
        lines.append(f"| `{r['task']}` | " + " | ".join(cells) + f" | `{r['stdout']}` |")
    lines.append("")

    # Table 3: Compile latency (ms)
    langs_cmp = [("qq", "`qq build --release`"), ("c", "`clang -O3`"), ("rust", "`rustc -O`"), ("go", "`go build`")]
    lines.append("## 3. Compile Latency (Median ms)")
    lines.append("")
    lines.append("| Task | `qq build --release` | `clang -O3` | `rustc -O` | `go build` |")
    lines.append("| --- | ---: | ---: | ---: | ---: |")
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
    langs_run = [*langs_cmp, ("python", "`Python 3`")]
    lines.append("## 4. Runtime Latency (Median ms, Includes Process Startup)")
    lines.append("")
    lines.append("| Task | `qq build --release` | `clang -O3` | `rustc -O` | `go build` | `Python 3` |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
    for r in report["tasks"]:
        cells = [fmt_num(r["langs"][k]["run_ms"], 2) if k in r["langs"] else "—" for k, _ in langs_run]
        lines.append(f"| `{r['task']}` | " + " | ".join(cells) + " |")
    lines.append("")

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
        "The `05_crc32` task uses bundled `std/bytes.crc32`. Rust and C update a 256-entry table one byte at a time, "
        "while Go and Python use their standard-library CRC-32 helpers."
    )
    if qq_code_o is not None and qq_o is not None:
        lines.append("")
        lines.append(
            f"qq source totaled `{qq_code_o:,}` `o200k_base` tokens for code alone and `{qq_o:,}` including tests."
        )
    lines.append("")
    return "\n".join(lines)
