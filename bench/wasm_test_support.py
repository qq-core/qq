"""Shared Wasm test checks and WASI command runners."""

from pathlib import Path
import subprocess

if __package__:
    from .torture_output import compiler_env
    from .verify_receipts import verified_wasm
    from .wasm_sections import imports
else:
    from torture_output import compiler_env
    from verify_receipts import verified_wasm
    from wasm_sections import imports

ROOT = Path(__file__).resolve().parents[1]


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def run(command, **kwargs):
    if "env" not in kwargs:
        kwargs["env"] = compiler_env()
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=60, **kwargs)


def build_wasm(qq, source, output, release, exports=(), *, target="web", verify=True, strict=False,
               simd=False, env=None, timeout=60):
    command = [str(qq), "build", "-t", target]
    if release:
        command.append("--release")
    if strict:
        command.append("--strict-borrows")
    if simd:
        command.append("--wasm-simd")
    if verify:
        command += ["--verify-output", "--receipt", "-"]
    for name in exports:
        command += ["--export", name]
    command += ["-o", str(output), str(source)]
    result = subprocess.run(command, cwd=ROOT, env=env, check=True, timeout=timeout,
                            stdout=subprocess.PIPE if verify else None)
    if verify:
        module = output / "app.wasm" if target == "web" else output
        return verified_wasm(result.stdout, module, target, release)


def build_wasi(qq, root, stem, source, release, exports=()):
    path = root / f"{stem}.qq"
    path.write_text(source)
    output = path.with_suffix(".wasm")
    receipt = path.with_suffix(".json")
    command = [str(qq), "build", "-t", "wasm32-wasi", "--verify-output",
               "--receipt", str(receipt), "-o", str(output), str(path)]
    if release:
        command.append("--release")
    for export in exports:
        command += ["--export", export]
    result = run(command)
    require(result.returncode == 0, (stem, result.stderr.decode()))
    verified_wasm(receipt.read_bytes(), output, "wasm32-wasi", release)
    imports(output.read_bytes())
    return output, command


def execute_wasi(wasmtime, wasm, arguments=(), environment=(), input=b"", status=0,
                 stdout=None, stderr=b"", stdin=None, directory=None):
    command = [wasmtime, "run"]
    if directory is not None:
        command.append(f"--dir={directory}::/")
    for value in environment:
        command += ["--env", value]
    command += [str(wasm), *arguments]
    options = {"stdin": stdin} if stdin is not None else {"input": input}
    result = run(command, **options)
    require(result.returncode == status, (wasm.name, result.returncode, result.stderr))
    if stdout is not None:
        require(result.stdout == stdout, (wasm.name, result.stdout, stdout))
    require(result.stderr == stderr, (wasm.name, result.stderr, stderr))
    return result.stdout
