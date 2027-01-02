"""Exercise macOS directory lookup and the descriptor walk past the whole-path limit."""
from contextlib import ExitStack
from pathlib import Path
import hashlib
import os
import subprocess
import sys
import tempfile

if sys.platform != "darwin":
    raise SystemExit(0)
if not __debug__:
    raise SystemExit("fs_parent_search requires Python assertions")
repo = Path(__file__).resolve().parents[2]
compiler = (repo / sys.argv[1]).resolve()
modes = sys.argv[2:] or ("aarch64", "native", "interp")
source = Path(__file__).with_suffix(".qq")
env = os.environ.copy()
env["QQ_STD"] = str(repo / "std")
env["QQ_CLANG_JOBS"] = "1"
with tempfile.TemporaryDirectory(prefix="qq_parent_search_", dir="/private/tmp") as tmp, \
     tempfile.TemporaryDirectory(prefix="qq_parent_alias_", dir="/private/var/tmp") as alias_tmp, ExitStack() as cleanup:
    # This legal macOS component exceeds 255 bytes in UTF-8.
    parent = Path(tmp) / ("é" * 128)
    parent.mkdir()
    (parent / "subdir").mkdir()
    child = parent / "child"
    child.write_text("unchanged")
    before = hashlib.sha256(child.read_bytes()).hexdigest()
    alias = Path(tmp) / "alias"
    alias.symlink_to(parent, target_is_directory=True)
    alias_parent = Path(alias_tmp) / parent.name
    alias_parent.mkdir()
    alias_child = alias_parent / "child"
    alias_child.write_text("unchanged")
    alias_before = hashlib.sha256(alias_child.read_bytes()).hexdigest()
    alias_path = Path("/var/tmp") / Path(alias_tmp).name / alias_parent.name
    long_path = Path(tmp)
    fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
    cleanup.callback(os.close, fd)
    for i in range(6):
        name = parent.name + str(i)
        os.mkdir(name, dir_fd=fd)
        cleanup.callback(os.rmdir, name, dir_fd=fd)
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
        cleanup.callback(os.close, fd)
        long_path /= name
    assert len(os.fsencode(long_path)) > 1023
    os.close(os.open("child", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd))
    cleanup.callback(os.unlink, "child", dir_fd=fd)
    parent.chmod(0o100)
    alias_parent.chmod(0o100)
    try:
        for mode in modes:
            result = subprocess.run(
                [compiler, "run", "-t", mode, "--strict-borrows", source, "--",
                 parent, alias, long_path, alias_path],
                cwd=repo, env=env, capture_output=True, text=True, timeout=90,
            )
            assert result.returncode == 0 and result.stdout.strip() == "opened", (
                mode, result.returncode, result.stdout, result.stderr
            )
            print(mode, "search-only, Unicode, long path and symlink checks passed", flush=True)
    finally:
        parent.chmod(0o700)
        alias_parent.chmod(0o700)
    assert hashlib.sha256(child.read_bytes()).hexdigest() == before
    assert hashlib.sha256(alias_child.read_bytes()).hexdigest() == alias_before
