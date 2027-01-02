"""Build macOS search-only parents and a descriptor walk past the whole-path limit."""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import hashlib
import os
import tempfile


def _unchanged(child, before):
    if hashlib.sha256(child.read_bytes()).digest() != before:
        raise AssertionError(f"file contents changed at {child}")


@contextmanager
def paths():
    with tempfile.TemporaryDirectory(prefix="qq_parent_search_", dir="/private/tmp") as tmp, \
         tempfile.TemporaryDirectory(prefix="qq_parent_alias_", dir="/private/var/tmp") as alias_tmp, \
         ExitStack() as cleanup:
        # This legal macOS component exceeds 255 bytes in UTF-8.
        component = "é" * 128
        parent = Path(tmp) / component
        alias_parent = Path(alias_tmp) / component
        for folder in (parent, alias_parent):
            folder.mkdir()
            child = folder / "child"
            child.write_bytes(b"unchanged")
            cleanup.callback(_unchanged, child, hashlib.sha256(child.read_bytes()).digest())
        (parent / "subdir").mkdir()
        alias = Path(tmp) / "alias"
        alias.symlink_to(parent, target_is_directory=True)
        alias_path = Path("/var/tmp") / Path(alias_tmp).name / component

        long_path = Path(tmp)
        fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
        cleanup.callback(os.close, fd)
        for i in range(6):
            name = component + str(i)
            os.mkdir(name, dir_fd=fd)
            cleanup.callback(os.rmdir, name, dir_fd=fd)
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
            cleanup.callback(os.close, fd)
            long_path /= name
        if len(os.fsencode(long_path)) <= 1023:
            raise AssertionError("expected a walk beyond the macOS path limit")
        os.close(os.open("child", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd))
        cleanup.callback(os.unlink, "child", dir_fd=fd)
        for folder in (parent, alias_parent):
            folder.chmod(0o100)
            cleanup.callback(folder.chmod, 0o700)
        yield parent, alias, long_path, alias_path
