"""Check the source line limit used by continuous integration."""

from pathlib import Path

SOURCE_ROOTS = (
    "src",
    "selfhost/src",
    "selfhost/mir",
    "selfhost/mir2",
    "selfhost/tests",
    "std",
    "examples",
    "tests",
    "bench",
)
LINE_LIMIT = 800


def main():
    over = []
    for root in SOURCE_ROOTS:
        for path in sorted(Path(root).rglob("*")):
            if path.suffix in (".rs", ".qq") and path.is_file():
                length = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
                if length > LINE_LIMIT:
                    over.append((str(path), length))
    print(f"OVER_{LINE_LIMIT}:", over)
    return int(bool(over))


if __name__ == "__main__":
    raise SystemExit(main())
