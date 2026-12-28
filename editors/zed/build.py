"""Build a Zed bundle from the grammar and icons in this checkout."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import urllib.request

HERE = Path(__file__).resolve().parent
GRAMMAR = HERE.parent / "tree-sitter-qq"
API = (0, 6, 0)
ZED = "3b41dc26161f439597e42a189131869c46775d8c"
WIT = "common context-server dap extension github http-client lsp nodejs platform process slash-command"
DIGEST = "b3f323a8b4871382bee375b4e42b082e528da28e3c710d3246d07624a3661667"


def run(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True)


def bindings(work, source):
    """Use the same pinned interface for online builds and local Zed checkouts."""
    wit = work / "wit"
    wit.mkdir()
    version = ".".join(map(str, API))
    base = f"https://raw.githubusercontent.com/zed-industries/zed/{ZED}/crates/extension_api/wit/since_v{version}"
    digest = hashlib.sha256()
    for stem in WIT.split():
        name = stem + ".wit"
        if source:
            data = (source / name).read_bytes()
        else:
            with urllib.request.urlopen(f"{base}/{name}", timeout=30) as response:
                data = response.read()
        digest.update(data)
        (wit / name).write_bytes(data)
    if digest.hexdigest() != DIGEST:
        raise SystemExit("Unexpected Zed extension interface. Check the pinned revision and the .wit files.")
    run("wit-bindgen", "c", "--autodrop-borrows", "yes", "--out-dir", work, wit)


def component(work, sdk, dest):
    run(sdk / "wasm32-wasip2-clang", "-std=c23", "-mexec-model=reactor", "-Os", "-I", work,
        HERE / "extension.c", work / "extension.c", work / "extension_component_type.o", "-o", dest)
    # Zed reads three big-endian u16s from a custom section. Both lengths fit in one LEB128 byte.
    name = b"zed:api-version"
    payload = bytes([len(name)]) + name + struct.pack(">HHH", *API)
    with dest.open("ab") as output:
        output.write(bytes([0, len(payload)]) + payload)


def grammar(work, sdk, dest):
    # Generate in isolation so stale native parser files cannot enter the bundle.
    src = work / "src"
    src.mkdir()
    for name in ("grammar.js", "tree-sitter.json"):
        shutil.copyfile(GRAMMAR / name, work / name)
    for path in (GRAMMAR / "src").glob("scanner*"):
        if path.suffix in (".c", ".h"):
            shutil.copyfile(path, src / path.name)
    run("tree-sitter", "generate", cwd=work)
    run(sdk / "clang", "-fPIC", "-shared", "-Os", "-Wl,--export=tree_sitter_qq",
        "-Wl,--max-memory=4294967296", "-I", src, src / "parser.c", src / "scanner.c", "-o", dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wit", type=Path, help="Zed since_v0.6.0 WIT directory for an offline build")
    parser.add_argument("--sdk", type=Path, default=os.environ.get("WASI_SDK_PATH"), help="WASI SDK directory")
    parser.add_argument("--out", type=Path, default=HERE / "dist" / "qq", help="bundle directory")
    args = parser.parse_args()
    if not args.sdk:
        parser.error("Set WASI_SDK_PATH or use --sdk to point to the WASI SDK.")
    sdk = args.sdk.resolve() / "bin"
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        bundle = work / "qq"
        (bundle / "grammars").mkdir(parents=True)
        bindings(work, args.wit)
        component(work, sdk, bundle / "extension.wasm")
        grammar(work, sdk, bundle / "grammars/qq.wasm")
        for name in ("extension.toml", "README.md"):
            shutil.copy(HERE / name, bundle)
        shutil.copy(HERE.parents[1] / "LICENSE", bundle)
        for name in ("languages", "debug_adapter_schemas", "icon_themes"):
            shutil.copytree(HERE / name, bundle / name)
        (bundle / "icons").mkdir()
        for name in ("qq-light.svg", "qq-dark.svg"):
            shutil.copy(HERE.parent / "vscode/media" / name, bundle / "icons" / name)
        shutil.copytree(bundle, args.out, dirs_exist_ok=True)
    print(f"Built {args.out}")


if __name__ == "__main__":
    main()
