"""Command arguments shared by the gzip benchmark and offline replay."""

LEVELS = (1, 6, 9)
REFERENCE_ENCODERS = {
    "flate2-rust": "flate2-rust-backend",
    "flate2-zng": "flate2-zlib-ng",
    "klauspost": "klauspost-compress",
    "zig": "zig-flate",
}
NATIVE_DECODERS = ("qq", "zlib-ng-native", "flate2-rust-backend")
NATIVE_PROGRAMS = frozenset((*NATIVE_DECODERS, *REFERENCE_ENCODERS.values()))
INLINE_CODECS = ("zlib", "zlib-ng", "cramjam")


def check_executables(programs, hashes):
    # Python codecs share an interpreter. Native programs must have distinct binaries.
    seen = {}
    for name in sorted(programs.keys() & (NATIVE_PROGRAMS | {"gzip"})):
        previous = seen.setdefault(hashes[name], name)
        if previous != name:
            raise ValueError(f"{previous} and {name} use the same executable")


def gnu_args(source, level, *, decode=False):
    return ["-dc", "--", source] if decode else ["-n", f"-{level}", "-c", "--", source]


def native_args(source, output, level, *, decoded_size=None):
    if decoded_size is not None:
        return ["-d", source, output, str(decoded_size)]
    return [source, output, str(level)]


def inline_stage(output):
    # Each arm has a private path inside the fresh benchmark directory.
    return output.with_name(f".{output.name}.pending")


def python_codec(codec, level, decode, *, decoder="bounded"):
    if codec == "cramjam":
        method = "decompress_into(a,b)" if decode else f"compress_into(a,b,{level})"
        return f"""import sys
import cramjam
a=cramjam.File(sys.argv[1])
b=cramjam.File(sys.argv[2],write=True,truncate=True)
cramjam.gzip.{method}
"""
    module = "import zlib" if codec == "zlib" else "from zlib_ng import zlib_ng as zlib"
    if decode and decoder == "single":
        create = "decompressobj(31)"
        body = """\
 while q:=a.read(65535):
  b.write(c.decompress(q))
 b.write(c.flush())
"""
    elif decode:
        create = "decompressobj(31)"
        # A short compressed read can expand into many MiB. Resume the same
        # member until EOF, when unused_data belongs to the next member.
        args, tail = {
            "bounded": ("q,1<<20", "c.unused_data if c.eof else c.unconsumed_tail"),
            "members": ("q", "c.unused_data"),
        }[decoder]
        body = f"""\
 while q:=a.read(65535):
  while q:
   if c.eof: c=zlib.decompressobj(31)
   b.write(c.decompress({args}))
   q={tail}
 if not c.eof: raise EOFError("incomplete gzip data")
"""
    else:
        create = f"compressobj({level},zlib.DEFLATED,31)"
        body = """\
 while q:=a.read(65535):
  b.write(c.compress(q))
 b.write(c.flush())
"""
    return f"""import sys
{module}
c=zlib.{create}
with open(sys.argv[1],'rb') as a,open(sys.argv[2],'wb') as b:
{body}"""
