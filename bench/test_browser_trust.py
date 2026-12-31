"""Audit the complete reviewed browser interface and its owned buffer transfer.

The compiler lists trust regions and effects. Only the source retains slice types,
argument pairs and the code around each call. Review changes to those files
before updating the per-module digests, including helpers and imports.
"""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
# Review complete definitions and imports. Only top-level documentation and the line ending style may vary.
REVIEWED = {
    "std/_owned_buf.qq": "8f62b5f62e8a3d941c8c3f1fc15ebe31eda198d7e6de81143856c8e0525a5e95",
    "std/web.qq": "82d8d5ee10efce844afcf445062333283be05a01336b3172de7bbb99818186e0",
    "std/webaudio.qq": "a3bed00196a7eb2e0cbe3cc48dd6c76e8db71b8ccad5b91d347f3282a3e8aa79",
    "std/webaudio_abi.qq": "99051e624b923acc07a98b440e4ef261363c7a65da6b1b4ae645cf2a71ad6a26",
    "std/webgl.qq": "94c2e15e281e4bbac46630bc0d8817b94373ce7a28cf6ef992bc2a95c605e15f",
    "std/webgl_abi.qq": "6462d34164f9c2f1c045318fbb42eccc2b0da3508908970d2d6405c4adea5df0",
    "std/webgl_const.qq": "5446bd499f519cad66393e131ea5f7a4c20fa4fa93d3708edac040d0e36adbf7",
}
# The ABI erases whether a host may write a slice. These are the mutable arguments
# of the checked wrappers, including the two writable frequency response arrays.
MUTABLE = {
    ("download", "data"): "[]byte",
    ("gpu_present", "rects"): "[]gfx.SdfRect",
    ("Context.read_pixels_typed", "pixels"): "[]T",
    ("Context.get_buffer_sub_data", "dst"): "[]T",
    ("Node.copy_curve", "data"): "[]f32",
    ("Node.frequency_response", "magnitude"): "[]f32",
    ("Node.frequency_response", "phase"): "[]f32",
    ("Buffer.copy_from_channel", "data"): "[]f32",
    ("Node.get_float_frequency_data", "data"): "[]f32",
    ("Node.get_byte_frequency_data", "data"): "[]byte",
    ("Node.get_float_time_domain_data", "data"): "[]f32",
    ("Node.get_byte_time_domain_data", "data"): "[]byte",
}
REGION = re.compile(r"\btrust[ \t]*\{((?:[^{}]|\{[^{}]*\})*)\}")
ADDRESS = re.compile(r"\((\w+)\.ptr as uint\) as word$")
SCALAR = re.compile(
    r"[a-zA-Z_]\w*(?:\.id)?|opts\.(?:power_preference|render_size|sample_rate|silent)|2|transparent as word"
)
BYTE_LENGTH = {
    "buffer_data", "buffer_sub_data", "get_buffer_sub_data", "read_pixels",
    "tex_image_2d", "tex_sub_image_2d", "tex_image_3d", "tex_sub_image_3d",
}
# These two wrappers have an explicit memory effect. Neither needs a trust block.
MEMORY = {
    "worker_data": (
        "worker_data(dst []byte) word uses io mem:",
        "if dst.len == 0 || dst.len > 0xffff_ffff: return 0",
        "_web_worker_data(dst.ptr, dst.len as word)",
    ),
    "gpu_present_raw": (
        "gpu_present_raw(e El, rects_ptr const *byte, count, w, h, clear_rgba word) bool uses io mem:",
        "if !e.valid() || w == 0 || h == 0: return false",
        "_web_gpu_present(e.id,if count==0: 0 else: (rects_ptr as uint) as word,count,w,h,clear_rgba)!=0",
    ),
}


def arguments(text, where):
    """Read from the opening parenthesis through its own close, including nested callback types."""
    start = 1
    depth = 0
    values = []
    for i, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                if i > 1:
                    values.append(text[start:i].strip())
                return values, text[i + 1:].strip()
        elif char == "," and depth == 1:
            values.append(text[start:i].strip())
            start = i + 1
    raise SystemExit(f"{where} missing closing parenthesis")


def direct_call(body, declarations, where):
    # get_active_uniforms is the only two-statement form. Expand its one address alias.
    address = "(uniform_indices.ptr as uint) as word"
    if "\n" in body:
        lines = body.splitlines()
        if (len(lines) != 2 or lines[0] != "addr=" + address
                or not lines[1].strip().startswith("host.get_active_uniforms(") or lines[1].count(",addr,") != 1):
            raise SystemExit(f"{where} expected a direct browser import")
        body = lines[1].strip().replace(",addr,", f",{address},")
    handle = "web.El{id="
    key, opening, rest = body.removeprefix(handle).partition("(")
    if not opening or key not in declarations:
        raise SystemExit(f"{where} expected a direct browser import")
    values, tail = arguments("(" + rest, where)
    allowed = ("}",) if body.startswith(handle) else ("", "!= 0", "!=0")
    if tail not in allowed:
        raise SystemExit(f"{where} unexpected tokens after {key}")
    return key, values


def sources():
    paths = {p.relative_to(ROOT).as_posix() for p in (ROOT / "std").rglob("web*.qq")}
    paths.add("std/_owned_buf.qq")
    if paths != REVIEWED.keys():
        raise SystemExit(f"Browser module set changed {sorted(paths ^ REVIEWED.keys())}")
    result = {}
    for path, expected in REVIEWED.items():
        data = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
        code = b"\n".join(line for line in data.split(b"\n") if not line.startswith(b"///"))
        if hashlib.sha256(code).hexdigest() != expected:
            raise SystemExit(f"Review browser binding changes in {path}")
        result[path] = data.decode("utf-8").split("\n")
    return result


def definition(lines, i):
    # A blank line can separate statements within one definition.
    first = last = i
    while first and (not lines[first] or lines[first][0].isspace()):
        first -= 1
    while last+1 < len(lines) and (not lines[last+1] or lines[last+1][0].isspace()):
        last += 1
    return "\n".join(lines[first:last+1]).rstrip()


def wrapper(lines, item, where):
    code = definition(lines, item["line"]-1)
    name = item["name"]
    if not re.match(re.escape(name) + r"(?:<\w+>)?\(", code):
        raise SystemExit(f"{where} expected a wrapper definition")
    signature, sep, body = code.partition(":")
    match = REGION.search(body)
    if not sep or not match or code.count("trust") != 1:
        raise SystemExit(f"{where} expected one trust expression")
    return signature, body[:match.start()].strip(), match[1].strip(), body[match.end():].strip()


def view_type(signature, name, view, where):
    if name == "open_with" and view in ("hint", "sink"):
        return "str"
    pattern = rf"\b{view}(?:, *\w+)* +((?:const )?\[\][\w.]+|str)\b"
    match = re.search(pattern, signature)
    if not match:
        raise SystemExit(f"{where} expected a slice or string parameter for {view}")
    return match[1]


def views(name, signature, before, key, values, mutable, where):
    checked = set()
    for i, value in enumerate(values):
        if ".ptr" not in value:
            continue
        match = ADDRESS.search(value)
        if not match or i+1 >= len(values):
            raise SystemExit(f"{where} expected a borrowed view at argument {i+1}")
        view = match[1]
        if match.start() and value[:match.start()] != f"if {view}.len == 0: 0 else: ":
            raise SystemExit(f"{where} unexpected address expression for {view}")
        kind = view_type(signature, name, view, where)
        if (name, view) in MUTABLE:
            if kind != MUTABLE[name, view]:
                raise SystemExit(f"{where} expected {MUTABLE[name, view]} for {view}")
            mutable.add((name, view))
        elif kind != "str" and not kind.startswith("const []"):
            raise SystemExit(f"{where} unexpected mutable argument {view}")
        expected = f"{view}.len as word"
        if key.removeprefix("host.") in BYTE_LENGTH:
            expected = f"_buffer_bytes<T>({view}.len)"
        elif key.startswith("_web_") and "_blit_rgba" in key:
            w, h = values[i+2:i+4]
            if f"n = _rgba_bytes({w}, {h}, {view}.len)" not in map(str.strip, before.splitlines()):
                raise SystemExit(f"{where} missing checked RGBA extent for {view}")
            expected = "n"
        if values[i+1] != expected:
            raise SystemExit(f"{where} expected {expected} after {view}.ptr")
        checked.update((i, i+1))
    return checked


def check_module(module, lines, sites, declarations, mutable):
    calls = {"_web_worker_data"} if module == "web" else set()
    borrowed = owned = text = 0
    for item in sites:
        name = item["name"]
        where = f"{item['file']}:{item['line']} {name}"
        signature, before, body, after = wrapper(lines, item, where)
        if module == "web" and name == "_Input.as_str":
            if before or after or body != "ptr[..len as uint] as str":
                raise SystemExit(f"{where} expected the event text view")
            text += 1
            continue
        key, values = direct_call(body, declarations, where)
        calls.add(key)
        decl = declarations[key]
        params, _ = arguments(decl[decl.index("("):], where)
        if len(values) != len(params):
            raise SystemExit(f"{where} expected {len(params)} arguments for {key}")
        checked = views(name, signature, before, key, values, mutable, where)
        borrowed += len(checked)//2
        if "fn(str)" in decl:
            bridge = "text_invoker<R>()" if module == "web" else "web.text_invoker<R>()"
            if values[-1] != bridge:
                raise SystemExit(f"{where} missing event-local text bridge")
            checked.add(len(values)-1)
        if "out_len" in decl:
            if params[-1] != "out_len *uint" or values[-1] != "&n":
                raise SystemExit(f"{where} unexpected output length argument")
            statements = [s.strip() for s in re.split(r"[;\n]", before) if s.strip()]
            if statements != ["n=0", "p="] or after.lstrip(";").strip() != "adopt(p,n)":
                raise SystemExit(f"{where} expected a zero length and immediate adoption")
            checked.add(len(values)-1)
            owned += 1
        if any(not SCALAR.fullmatch(value) for i, value in enumerate(values) if i not in checked):
            raise SystemExit(f"{where} expected simple scalar arguments")
    if calls != declarations.keys() or text != int(module == "web"):
        raise SystemExit(f"{module} incomplete browser coverage {sorted(calls ^ declarations.keys())}")
    print(f"{module}  {len(sites)-text} calls  {borrowed} views  {owned} owned results  {text} event views")
    return borrowed, owned


def check(report, lines):
    kinds = {"trust": 501, "uses_mem": 457 + len(MEMORY), "extern": 499}
    total = sum(len(rows) - (rows[-1] == "") for rows in lines.values())
    if report["files"] != len(lines) or report["tcb_files"] != 6 or report["lines"] != total:
        raise SystemExit("Unexpected browser file counts")
    if any(report[k] for k in ("trust_arena", "uses_mmio", "asm_u32", "axioms")):
        raise SystemExit("Unexpected browser audit coverage")
    if any(report[k] != n for k, n in kinds.items()) or Counter(r["kind"] for r in report["items"]) != kinds:
        raise SystemExit("Unexpected browser operation counts")
    imports = {p: {} for p in lines}
    sites = {p: [] for p in lines}
    # Check declared memory effects by source location, even when the audit lists the effect first.
    declared_mem = set()
    reported_mem = set()
    seen = set()
    for item in report["items"]:
        p, name, kind, i = (item[k] for k in ("file", "name", "kind", "line"))
        if p not in lines or not 1 <= i <= len(lines[p]) or (p, name, kind) in seen:
            raise SystemExit(f"{p} unexpected site {name} at line {i}")
        seen.add((p, name, kind))
        if kind == "extern":
            declaration = lines[p][i-1]
            if not declaration.startswith("extern ") or f" {name}(" not in declaration:
                raise SystemExit(f"{p} expected declaration of {name} at line {i}")
            imports[p][name] = declaration
            if declaration.endswith(" uses io mem"):
                declared_mem.add((p, name, i))
        elif kind == "trust":
            if "trust" not in lines[p][i-1]:
                raise SystemExit(f"{p} expected a trust expression on line {i}")
            sites[p].append(item)
        elif lines[p][i-1].startswith("extern "):
            reported_mem.add((p, name, i))
        else:
            body = tuple(line.strip() for line in definition(lines[p], i-1).splitlines() if line.strip())
            if p != "std/web.qq" or body != MEMORY.get(name):
                raise SystemExit(f"{p} unexpected memory wrapper {name}")
    if reported_mem != declared_mem:
        raise SystemExit("Browser memory effects differ from import declarations")
    if [r["name"] for r in sites["std/_owned_buf.qq"]] != ["adopt"]:
        raise SystemExit("Expected one owned buffer transfer")
    mutable = set()
    borrowed = owned = 0
    for module in ("web", "webgl", "webaudio"):
        p = f"std/{module}.qq"
        abi = f"std/{module}_abi.qq"
        host = {f"host.{name}": decl for name, decl in imports.get(abi, {}).items()}
        b, o = check_module(module, lines[p], sites[p], imports[p] | host, mutable)
        borrowed += b
        owned += o
    if mutable != MUTABLE.keys() or (borrowed, owned) != (108, 40):
        raise SystemExit("Incomplete browser transfers")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    lines = sources()
    command = [args.qq.resolve(), "audit", "--no-deps", "--json", *lines]
    check(json.loads(subprocess.check_output(command, cwd=ROOT)), lines)


if __name__ == "__main__":
    main()
