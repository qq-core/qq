"""Linux libraries and runtime settings for benchmark cohorts."""
from hashlib import sha256
import json
import os
from pathlib import PurePosixPath
import re

from .flagship import linked_libraries


_LOADER_VARIABLES = ("GLIBC_TUNABLES", "LD_AUDIT", "LD_BIND_NOW", "LD_DYNAMIC_WEAK",
                     "LD_HWCAP_MASK", "LD_LIBRARY_PATH", "LD_PRELOAD")
_ALLOCATOR_VARIABLES = ("MALLOC_ARENA_MAX", "MALLOC_ARENA_TEST", "MALLOC_CHECK_", "MALLOC_MMAP_MAX_",
                        "MALLOC_MMAP_THRESHOLD_", "MALLOC_PERTURB_", "MALLOC_TOP_PAD_", "MALLOC_TRIM_THRESHOLD_")


def settings_fingerprint(*, extra_variables=(), env=None):
    """Record selected settings without storing their values."""
    launch = os.environ if env is None else env
    # Include unset allocator settings so older cohorts cannot be mistaken for verified defaults.
    settings = {key: launch.get(key) for key in (*_LOADER_VARIABLES, *_ALLOCATOR_VARIABLES, *extra_variables)}
    return sha256(json.dumps(settings).encode()).hexdigest()


def driver_scheduler():
    """Record the Linux launcher's policy, static priority and nice value."""
    return dict(policy=os.sched_getscheduler(0), priority=os.sched_getparam(0).sched_priority,
                nice=os.getpriority(os.PRIO_PROCESS, 0))


def check_driver_scheduler(expected):
    if driver_scheduler() != expected:
        raise ValueError("Driver scheduling changed during measurement")


def validate_driver_scheduler(scheduler):
    if (not isinstance(scheduler, dict)
            or any(type(scheduler.get(k)) is not int for k in ("policy", "priority", "nice"))
            or scheduler["policy"] < 0 or not 0 <= scheduler["priority"] <= 99
            or not -20 <= scheduler["nice"] <= 19):
        raise ValueError("Invalid recorded driver scheduling settings")


def capture_runtime(programs, *, cwd=None, extra_variables=(), env=None, include_scheduler=True):
    """Record Linux dependencies resolved by ldd and selected runtime settings."""
    launch = os.environ if env is None else env
    libraries = {name: linked_libraries(binary, cwd=cwd, env=launch) for name, binary in programs.items()}
    settings = settings_fingerprint(extra_variables=extra_variables, env=launch)
    runtime = dict(libraries=libraries, settings_sha256=settings)
    if include_scheduler:
        runtime["driver_scheduler"] = driver_scheduler()
    return runtime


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
    # Older reports can still be read, but cannot be continued with a new runtime record.
    if "driver_scheduler" in runtime:
        validate_driver_scheduler(runtime["driver_scheduler"])
    return libraries
