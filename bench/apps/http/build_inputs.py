"""Files used to build and measure each HTTP server, shared with the independent replay."""

from apps.flagship import APPS

HARNESS = (
    "../flagship.py", "../interleave.py", "../release.py", "../runtime.py",
    "../../direct_host.py", "../../measure.py", "../../verify_receipts.py", "../../wasm_sections.py",
    "../../agent_cost/compare_langs.py", "../../agent_cost/compare_report.py",
    "check.py", "build.py", "build_inputs.py", "measure.c", "load.py", "../rg/isolation.py",
    "../sibling_snapshot.py", "qq_release.py", "run.py", "sibling_activity.py",
)


def inputs(name):
    """Return production sources and dependency files separately for source counts."""
    if name == "qq":
        return list(APPS["http"]), []
    if name in ("nethttp", "fasthttp"):
        handler = "http" if name == "nethttp" else "fast"
        return ["go/usage.go", f"go/{handler}.go"], ["go/go.mod", "go/go.sum"]
    if name == "hyper":
        return ["rust/src/main.rs"], ["rust/Cargo.toml", "rust/Cargo.lock"]
    if name == "blood":
        return ["blood/src/main.blood"], ["blood/package.blood", "blood/package.lock"]
    if name == "c":
        return ["http.c"], []
    raise ValueError(f"Unknown HTTP server {name}")


def server_files(name):
    """List the complete source inventory, including module manifests and lock files."""
    sources, dependencies = inputs(name)
    return sources + dependencies
