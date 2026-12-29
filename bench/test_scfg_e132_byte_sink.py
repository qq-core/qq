"""Check forwarded byte destinations inside a private copy of the standard library."""
import json
import os
import shutil
import subprocess

if __package__:
    from .safety_cfg_cutover import ROOT, check_report, signature
else:
    from safety_cfg_cutover import ROOT, check_report, signature


def _read_helpers():
    leaf = """pkg read_signed(fd uint,out bytes) int uses io:
 trust {read_fd(fd,out.ptr,out.len)}
"""
    window = """pkg read_window(fd uint,out bytes) uint!read uses io:
 if out.len==0: return 0
 n=read_signed(out=out,fd=fd)
 n>=0&&(n as uint)<=out.len else read
 n as uint
"""
    return "\n".join((
        leaf, window,
        window.replace("read_window(", "read_observe(").replace("(n as uint)<=out.len", "out[0]==0"),
        leaf.replace("read_signed(", "read_short(").replace("out.len", "0"),
        leaf.replace("read_signed(", "write_signed(").replace("read_fd(", "write_fd("),
    ))


def _file_reads():
    exact = """import std/bytes
import std/fs
read_file(dst bytes) uint!read|eof uses io:
 file=fs.open("fixtures/example.txt") !open: fail read
 file.read_exact(dst)?
 dst.len
struct Reader: src str, flag bool
Reader.read(dst bytes) uint!read|eof uses io:
 if flag: return read_file(dst)?
 bytes.copy_slice(dst,src)
f() uint uses io:
 r=Reader{src="ab"}
 b byte[2]
 _=r.read(b[..1]) !_: return 0
 _=r.read(b[1..]) !_: return 0
 0
"""
    call = " file.read_exact(dst)?\n dst.len"
    for method in ("read", "read_into"):
        yield f"file_local_{method}", exact.replace(call, f" file.{method}(dst)?"), False
    yield "file_exact", exact, False
    yield "file_window", exact.replace(call, " file.read_into(dst[..dst.len])?"), False
    bound = " if dst.len==0: return 0\n file.read_into(dst[(if dst[0]==0: 0 else: 1)..])?"
    yield "file_window_observation", exact.replace(call, bound), [("E132", 15, 4)]
    loop = " while dst.len>0&&dst[0]==0: return file.read_into(dst)?\n 0"
    yield "file_loop_observation", exact.replace(call, loop), [("E132", 15, 4)]


def expected_sites(source, conflict):
    if isinstance(conflict, list):
        return conflict
    if not conflict:
        return []
    line = len(source.splitlines())
    col, *extra = conflict if isinstance(conflict, tuple) else (2,)
    return [("E132", line, col)] + [(code, line, pos) for code, pos in extra]


def _caller_ranges(reader):
    def loop(text):
        return reader.replace("\n 0\n", f"\n for {text}\n 0\n")

    yield "range_later", loop("i..1: assert(i==0)"), False
    yield "range_filtered", loop("i in 0..2 if i<1 inv i<=2: assert(i==0)"), False
    length = "count(b[..])"
    for name, text in (
        ("start", f"i in {length}..3: assert(i<3)"),
        ("end", f"i..{length}: assert(i<2)"),
        ("filter", f"i..1 if {length}==2: assert(i==0)"),
        ("invariant", f"i..2 inv i<={length}: assert(i<2)"),
        ("nested", f"i..1:\n  for j..2: _={length}"),
    ):
        source = loop(text).replace("struct Reader", "count(view bytes) uint: view.len\nstruct Reader")
        yield f"range_{name}", source, [("E132", 12, 4)]


def _array_outputs():
    packet = """import std/bytes
struct Packet: data byte[2]
Packet.fill(s *Packet):
 s.data[0]=97
 _=bytes.copy_slice(data[..],s.data[..])
main():
 r Packet
 s Packet
 for i..2: r.fill(&s)
 assert(r.data[0]==97)
"""
    yield "array_output", packet, False
    yield "array_twice", packet.replace("for i..2: ", "r.fill(&s)\n "), False
    args = "data[..],s.data[..]"
    dynamic = packet.replace("s.data[0]=97", "n=1 as uint\n s.data[n-1]=s.data[1]+97")
    yield "array_named", dynamic.replace(args, "src=s.data[..n],dst=data[..n]"), False
    yield "array_store", packet.replace(" s.data[0]", " data[1]=s.data[1]\n s.data[0]"), False
    same = packet.replace(" s Packet\n", "").replace("r.fill(&s)", "r.fill(&r)")
    yield "array_same", same, [("E132", 8, 12)]
    yield "array_reversed", packet.replace(args, "s.data[..],data[..]"), [("E132", 9, 12)]
    saved = packet.replace(" for i", " t=&s\n for i").replace("r.fill(&s)", "r.fill(t)")
    yield "array_indirect", saved, [("E130", 10, 12), ("E130", 11, 9)]
    old = packet.replace(" for i", " v=s.data[..]\n for i").replace("assert(r.data[0]==97)", "_=v[0]")
    yield "array_prior", old, [("E130", 11, 4)]
    unpack = packet.replace("byte[2]", "byte[16]").replace(
        "assert(r.data[0]==97)", "_=extract(r.data[..])\nextract(dst bytes) byte: trust { (*(dst.ptr as *str))[0] }")
    yield "array_unpack", unpack, [("E130", 9, 12), ("E130", 10, 12)]
    copier = """copy_slice(dst bytes,src const []byte) uint:
 n=src.len
 n min=dst.len
 trust { if n>0: memcpy(dst.ptr,src.ptr,n) }
 dst[0] as uint"""
    observe = packet.replace("import std/bytes", copier).replace("bytes.copy_slice", "copy_slice")
    yield "array_observe", observe, [("E130", 13, 12), ("E130", 14, 9)]


def _observations(reader, keep):
    def after(text, source=reader):
        return source.replace("\n 0\n", f"\n assert({text})\n 0\n")

    yield "observe_byte", after("b[0]<=255"), False
    yield "observe_both", after("b[0]!=b[1]"), False
    offset = after("b[index(b[..])]==1") + "index(v bytes) uint: v.len-1\n"
    yield "observe_index", offset, [("E132", 11, 4)]
    saved = after("*saved==1").replace(" _=r.read(b[1", " saved=&b[1]\n _=r.read(b[1")
    yield "observe_ptr", saved, [("E132", 12, 4)]
    yield "observe_retain", after("b[0]<=255", keep), [("E132", 12, 4)]


def _cases():
    yield from _array_outputs()
    reader = """import std/bytes
import std/io
struct Reader: src str, flag bool
Reader.read(dst bytes) uint!read uses io:
 if flag: return io.read_bytes_fd(0,dst)?
 bytes.copy_slice(dst,src)
f() uint uses io:
 r=Reader{src="ab"}
 b byte[2]
 _=r.read(b[..1]) !_: return 0
 _=r.read(b[1..]) !_: return 0
 0
"""
    yield "fd", reader, False
    yield from _caller_ranges(reader)
    yield "named", reader.replace("0,dst", "buf=dst,fd=0"), False
    window = reader.replace("0,dst", "buf=dst[..dst.len],fd=0")
    yield "named_read_window", window, False
    yield "stdin", reader.replace("read_bytes_fd(0,dst)", "read_stdin_bytes(dst)"), False
    yield from _file_reads()
    call = "read_bytes_fd(0,dst)?"
    yield "renamed_read", reader.replace(call, "read_window(out=dst,fd=0)?"), False
    yield "read_observe", reader.replace(call, "read_observe(0,dst)?"), [("E132", 11, 4)]
    yield "read_short", reader.replace(call, "read_short(0,dst) as uint"), [("E132", 11, 4)]
    yield "write_signed", reader.replace(call, "write_signed(1,dst) as uint"), [("E132", 11, 4)]
    keep = reader.replace(" bytes.copy_slice(dst,src)", " src=dst[..] as str\n dst.len")
    yield from _observations(reader, keep)
    yield "retain", keep, [("E132", 12, 4)]
    yield "body", reader.replace(" bytes.copy_slice", " _=dst[0]\n bytes.copy_slice"), [("E132", 12, 4)]
    other = "read_bytes_fd(fd uint,buf bytes) uint!read uses io: buf[0] as uint\n"
    user = reader.replace("import std/io\n", other).replace("io.read_bytes_fd", "read_bytes_fd")
    yield "user", user, [("E132", 11, 4)]
    yield "later", reader.replace("0,dst", "buf=dst,fd=dst[0] as uint"), [("E132", 11, 4)]
    timed = (reader.replace("read(dst bytes)", "read(dst bytes,limit uint)")
             .replace("bytes.copy_slice(dst,src)", "bytes.copy_slice(dst,src[..limit])")
             .replace("read(b[..1])", "read(limit=1,dst=b[..1])")
             .replace("read(b[1..])", "read(limit=1,dst=b[1..])"))
    yield "scalar_named", timed, False
    retain_timed = timed.replace(" bytes.copy_slice(dst,src[..limit])", " src=dst[..] as str\n dst.len")
    yield "scalar_retain", retain_timed, [("E132", 12, 4)]
    guard = "struct Guard: text str\nGuard.close(): _=text.len\n"
    scoped = timed.replace("f() uint uses io:", guard + "f() uint uses io:").replace(
        " b byte[2]", " b byte[2]\n use g=Guard{text=\"kept\"}")
    yield "scalar_scoped", scoped, False
    expose = scoped.replace('Guard{text="kept"}', 'Guard{text=b[..] as str}')
    yield "scalar_scoped_expose", expose, [("E132", 14, 4)]


def byte_sinks(binaries, folder):
    sdk = shutil.copytree(ROOT / "std", folder / "std")
    io = sdk / "io.qq"
    io.write_text(io.read_text() + "\n" + _read_helpers())

    def run(binary, path):
        proc = subprocess.run(
            [binary, "check", "--json", "--safety-cfg-cutover", path],
            cwd=ROOT, env=dict(os.environ, QQ_STD=str(sdk)), capture_output=True, text=True, timeout=60,
        )
        data = json.loads(proc.stdout)
        rows = check_report(data, proc.returncode, require_solver_work=True)
        for row in rows:
            if row["level"] != "error" or row["file"] not in (str(path), "std/" + path.name):
                raise AssertionError((name, row))
        return signature(rows, sdk), [(r["code"], r["line"], r["col"]) for r in rows]

    count = 0
    for name, source, conflict in _cases():
        path = folder / "io.qq" if name == "user" else sdk / f"reader_{name}.qq"
        path.write_text(source)
        reports = [run(binary, path) for binary in binaries]
        expected = expected_sites(source, conflict)
        if reports[0][1] != expected or any(report != reports[0] for report in reports[1:]):
            raise AssertionError((name, [report[1] for report in reports], expected))
        count += 1
    return count
