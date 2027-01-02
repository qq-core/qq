"""Exercise macOS directory lookup and the descriptor walk past the whole-path limit."""
from pathlib import Path
import os
import subprocess
import sys


def main():
    repo = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(repo / "bench"))
    from direct_parent_search import paths

    compiler = (repo / sys.argv[1]).resolve()
    modes = sys.argv[2:] or ("aarch64", "native", "interp")
    source = Path(__file__).with_suffix(".qq")
    env = dict(os.environ, QQ_STD=str(repo / "std"), QQ_CLANG_JOBS="1")
    with paths() as inputs:
        for mode in modes:
            result = subprocess.run(
                [compiler, "run", "-t", mode, "--strict-borrows", source, "--", *inputs],
                cwd=repo, env=env, capture_output=True, text=True, timeout=90,
            )
            if result.returncode or result.stdout.strip() != "opened":
                raise AssertionError((mode, result.returncode, result.stdout, result.stderr))
            print(mode, "search-only, Unicode, long path and symlink checks passed", flush=True)


if __name__ == "__main__" and sys.platform == "darwin":
    main()
