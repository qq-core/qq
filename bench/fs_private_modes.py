"""Verify private temporary paths with a symlinked base and a restrictive umask."""
import os
import subprocess
import tempfile
from pathlib import Path

from test_sys_stdlib import run

PRIVATE = '''import std/fs
main() int uses io alloc:
 d=fs.temp_dir_new("resolved-")?
 if !fs.is_dir(d.as_str())||fs.stat(d.as_str())?.mode&0o777!=0o700: return 14
 fs.remove_all(d.as_str())?
 tp=fs.temp_file_path("resolved-path-")?
 fs.write_atomic(tp.as_str(),"ok") !_ { return 15 }
 fs.remove_all(tp.as_str())?
 f,fp=fs.temp_file_new("resolved-file-")?
 f.write_all("ok") !_ { return 16 }
 f.close()
 fs.write_atomic(fp.as_str(),"updated") !_ { return 17 }
 fs.remove_all(fp.as_str())?
 0
'''


def private_settings(tmp, settings):
    (tmp / "private").mkdir(mode=0o700)
    link = tmp / "private-link"
    link.symlink_to(tmp / "private", target_is_directory=True)
    return dict(settings, TMPDIR=str(link))


def _check_empty(settings):
    if any(Path(settings["TMPDIR"]).iterdir()):
        raise AssertionError("private mode probe left temporary files")


def private_mode(cmd, tmp, settings, drop):
    run(cmd, tmp, settings)
    _check_empty(settings)

    # An owner with no search bit cannot resolve "." inside a new directory.
    def masked(child, **kwargs):
        subprocess.run(cmd, cwd=tmp, env=child, check=True, timeout=30, umask=0o100, **kwargs)
        _check_empty(child)

    if not drop or os.geteuid() != 0:
        masked(settings)
        return
    # The child starts in tmp but has to traverse the resolved TMPDIR from the root.
    with tempfile.TemporaryDirectory(prefix="qq-fs-mode-", dir="/tmp") as td:
        base = Path(td).resolve()
        child = private_settings(base, settings)
        os.chown(base / "private", 65534, 65534)
        base.chmod(0o711)
        masked(child, user=65534, group=65534, extra_groups=[])
