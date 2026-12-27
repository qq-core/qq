"""Linux library and loader settings records for benchmark cohorts."""
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath
import re

from .flagship import linked_libraries


_LOADER_VARIABLES = ("GLIBC_TUNABLES", "LD_AUDIT", "LD_BIND_NOW", "LD_DYNAMIC_WEAK",
                     "LD_HWCAP_MASK", "LD_LIBRARY_PATH", "LD_PRELOAD")


def settings_fingerprint(*, extra_variables=(), env=None):
    """Record selected settings without storing their values."""
    launch = os.environ if env is None else env
    settings = json.dumps({key: launch.get(key) for key in (*_LOADER_VARIABLES, *extra_variables)})
    return sha256(settings.encode()).hexdigest()


def capture_runtime(programs, *, cwd=None, extra_variables=(), env=None):
    """Record Linux dependencies resolved by ldd and selected launch settings."""
    launch = os.environ if env is None else env
    libraries = {name: linked_libraries(binary, cwd=cwd, env=launch) for name, binary in programs.items()}
    return dict(libraries=libraries, settings_sha256=settings_fingerprint(extra_variables=extra_variables, env=launch))


def validate_runtime(runtime, programs):
    """Check a saved runtime record without loading programs or libraries."""
    def is_sha256(value):
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)

    def is_library(lib):
        return (isinstance(lib, dict) and isinstance(lib.get("name"), str) and bool(lib["name"])
                and isinstance(lib.get("path"), str) and PurePosixPath(lib["path"]).is_absolute()
                and is_sha256(lib.get("sha256")) and type(lib.get("bytes")) is int and lib["bytes"] > 0)

    libraries = runtime.get("libraries") if isinstance(runtime, dict) else None
    if (not isinstance(libraries, dict) or set(libraries) != set(programs)
            or not is_sha256(runtime.get("settings_sha256"))
            or any(not isinstance(group, list) or not all(map(is_library, group)) for group in libraries.values())):
        raise ValueError("Invalid recorded runtime libraries or loader settings")
    return libraries
