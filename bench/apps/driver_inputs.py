"""Shared runner sources, relative to bench so saved paths are independent of the checkout."""

TOOLS = {
    "driver-inputs": "apps/driver_inputs.py",
    "measure": "measure.py",
    "token-counter": "agent_cost/compare_langs.py",
    "comparison-report": "agent_cost/compare_report.py",
    "wasm-sections": "wasm_sections.py",
}

# Search and data use app-relative paths. Their source_snapshot adds the receipt checks.
APP_TOOLS = tuple(f"../../{path}" for path in TOOLS.values())
SHARED = {
    **TOOLS,
    "flagship": "apps/flagship.py",
    "release-check": "apps/release.py",
    "receipt-validator": "verify_receipts.py",
    "direct-host": "direct_host.py",
}
