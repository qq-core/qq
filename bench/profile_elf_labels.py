"""Check source locations and stable names for specialized ELF callbacks."""
import re


def check_lambda_labels(qq, root, target, run):
    # A second closure takes the old function number. The original stays on the same line and column.
    src = root / "anon.qq"
    exe = root / f"{target}-anon"
    for extra in ("", " print_u(apply(|x| x+1))"):
        src.write_text("apply(f fn(uint) uint) uint: f(3)\nmain() uses io:\n" + extra + "\n print_u(apply(|x| x*2))\n")
        run(qq, "build", "-t", target, "--profile", "--verify-output", "-o", exe, src, cwd=root)
        symbols = run("readelf", "-Ws", exe).stdout.splitlines()
        sites = [line.split()[1] for line in symbols if line.endswith(" <lambda@4:16>")]
        if len(sites) != 1:
            raise AssertionError((target, "expected one <lambda@4:16>", sites))
        location = run("addr2line", "-e", exe, sites[0]).stdout.strip()
        if not location.endswith("anon.qq:4"):
            raise AssertionError((target, location))
    # Sampling just one of two specializations still identifies the enclosing type.
    for module in ("left", "right"):
        (root / f"{module}.qq").write_text("struct Item: x uint\n")
    src.write_text("""import left
import right
apply(f fn(uint) uint) uint: f(3)
twice<T>(value T) uint: apply(|x| x*2)
main() uses io:
 print_u(twice(1))
 print_u(twice("str"))
 print_u(twice(left.Item{1}))
 print_u(twice(right.Item{1}))
""")
    run(qq, "build", "-t", target, "--profile", "--verify-output", "-o", exe, src, cwd=root)
    labels = re.findall(r"<lambda@4:[0-9]+>\$(\S+)\$[0-9]+", run("readelf", "-Ws", exe).stdout)
    if sorted(labels) != ["left.Item", "right.Item", "str", "u64"]:
        raise AssertionError((target, labels))
    # Both the parameter's dispatch bridge and the move expression have an invocation method.
    src.write_text("""apply(f OwnedFn(uint) uint) uint uses alloc: f(3)
main() uses io alloc: print_u(apply(move |x| { x+1 }))
""")
    run(qq, "build", "-t", target, "--profile", "--verify-output", "-o", exe, src, cwd=root)
    funcs = [s.split() for s in run("readelf", "-Ws", exe).stdout.splitlines() if " FUNC " in s]
    moves = [(row[-1], row[1]) for row in funcs if "<lambda@" in row[-1]]
    bridges = [row for row in funcs if row[-1].startswith("__erased$h")]
    if [name for name, _ in moves] != ["<lambda@2:37>"] or len(bridges) != 2:
        raise AssertionError((target, moves, bridges))
    if sorted(row[-1].rsplit(".", 1)[-1] for row in bridges) != ["__invoke$", "close"]:
        raise AssertionError((target, bridges))
    # Neither the dispatch nor cleanup code belongs to the first declaration of this signature.
    pcs = [hex(int(row[1], 16) + offset) for row in bridges for offset in (0, int(row[2])-1)]
    sites = run("addr2line", "-e", exe, *pcs).stdout.splitlines()
    if len(sites) != len(pcs) or any(site not in ("??:0", "??:?") for site in sites):
        raise AssertionError((target, sites))
    location = run("addr2line", "-e", exe, moves[0][1]).stdout.strip()
    if not location.endswith("anon.qq:2"):
        raise AssertionError((target, location))
