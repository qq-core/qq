"""Check call aliasing when operand uses occur at different points in control flow."""
from collections import Counter


def nested_writes():
    nested = """see(a *uint,b bool) uint: *a
set(a *uint) uint { *a=2; 1 }
f():
 x=1
"""
    for name, expr, bad in (
        ("chain", "0<set(&x)<3", True),
        ("item", "1 in 0,set(&x)", True),
        ("searched", "set(&x) in 0,1", True),
        ("other", "0<set(&y)<3", False),
        ("range_end", "if true { for i..set(&x): i; true } else: false", True),
        ("range_start", "if true { for i in set(&x)..3: i; true } else: false", True),
        ("iter", "if true { for i in [set(&x)]: i; true } else: false", True),
    ):
        yield "nested_" + name, nested + f" y=2\n see(&x,({expr}))\n", bad

    row = """struct Row: view str,n uint
write(dst bytes,r Row,k uint) uint:
 dst[0]=65
 r.n+k
bump(dst bytes) uint { dst[0]=66; 0 }
f(dst bytes,i uint) uint:
 r=Row{dst[..] as str,7}
 ids uint[2]=[8,9]
"""
    for name, args, bad in (
        ("local", "dst,r,ids[i-1]", False),
        ("named", "k=ids[i],r=r,dst=dst", False),
        ("index_write", "dst,r,ids[bump(dst)]", True),
        ("index_view", "dst,r,ids[r.view.len]", True),
    ):
        yield "copy_array_" + name, row + f" write({args})\n", bad
    call = " write(dst,r,ids[i])\n"
    yield "copy_array_observed", row.replace("r.n+k", "r.view.len+k") + call, True
    yield "copy_array_slice", row + " s=ids[..]\n" + call.replace("ids", "s"), True
    yield "copy_array_addressed", row + " p=&ids\n" + call, True

    host = """struct Host: data byte[4],tag uint
struct Row: view str,n uint
write(dst *Host,r Row,k uint) uint:
 dst.data[0]=65
 r.n+k
f(dst,other *Host,i uint) uint:
 r=Row{dst.data[..] as str,7}
 ids uint[2]=[8,9]
"""
    for name, setup, expr, bad in (
        ("field", "p=&dst.tag", "ids[i-1]", False),
        ("sum", "p=&dst.tag", "i+1", False),
        ("slot", "p=&dst", "ids[i-1]", True),
        ("rebind", "p=&(dst as *Host)\n *p=other", "ids[i-1]", True),
    ):
        yield "copy_host_" + name, host + f" {setup}\n write(dst,r,{expr})\n", bad

    catch = """copy_value_or_fail(a *uint,b const *uint) uint!same:
 saved=*a
 *a=*b
 if saved==0: fail same
 saved
f(s []uint,i,j uint):
"""
    call = "_=copy_value_or_fail(&s[i],&s[j]) !same: 0"
    yield "catch_guarded", catch + f" if i<j: {call}\n", False
    yield "catch_guarded_after_return", catch + f" if i>=j: return\n {call}\n", False
    yield "catch_weak_guard", catch + f" if i<=j: {call}\n", (13,)
    yield "catch_changed_index", catch + f" if i<j:\n  i=j\n  {call}\n", (5,)


def output_order():
    row = """struct Row: view str,n uint
write(dst bytes,v Row,out *uint):
 dst[0]=65
 *out=v.n
f(dst bytes):
 r=Row{dst[..] as str,7}
 x=0
"""
    local = row + " write(dst,r,&x)\n"
    array = local.replace("*uint", "*uint[4]").replace("*out=", "(*out)[0]=").replace("x=0", "x uint[4]")
    alias = row.replace("out *uint", "out,other *uint") + " y=0\n write(dst,r,&x,&y)\n"
    helper = "touch(x *uint[4]): (*x)[0]=7\n"
    yield "later_array", helper + array + " touch(&x)\n", False
    before = array.replace(" write(dst,r,", " touch(&x)\n write(dst,r,")
    yield "later_prior", helper + before, True
    branch = " if r.n!=0: touch(&x)\n"
    yield "later_branch", helper + array + branch, False
    loop = array.replace(" write(dst,r,&x)", " for i..2:\n  write(dst,r,&x)\n  touch(&x)")
    yield "later_loop", helper + loop, [("E132", 10, 3)]
    read = loop.replace("touch(&x)", "_=x[0]")
    yield "later_loop_read", read, [("E132", 9, 3)]
    deferred = loop.replace("touch(&x)", "defer { touch(&x) }\n  if i==0: continue")
    yield "later_continue", helper + deferred, [("E132", 10, 3)]
    on_exit = array.replace(" write(dst,r,", " defer { touch(&x) }\n write(dst,r,")
    yield "later_deferred", helper + on_exit, False
    joined = array.replace(" write(dst,r,", " if r.n!=0: write(dst,r,")
    yield "later_join", helper + joined + " touch(&x)\n", False
    alias = alias.replace("&y)", "&x)")
    yield "later_same", alias + " _=x\n", [("E132", 9, 2)]
    condition = array.replace("out *uint[4]):", "out *uint[4]) bool:")
    condition = condition.replace(" (*out)[0]=v.n", " (*out)[0]=v.n\n v.n!=0")
    condition = condition.replace(" write(dst,r,&x)", " while write(dst,r,&x):\n  touch(&x)")
    yield "later_condition", helper + condition, [("E132", 10, 8)]
    yield "later_condition_break", helper + condition + "  break\n", False


def operand_reports(path, binaries, check, expected):
    """Check Stage 0 sites and compare deferred Selfhost effects with immediate writes."""
    reports = [check(binary, path) for binary in binaries]
    name = path.stem
    if len(reports) == 2 and reports[0][:2] != (expected, 0):
        return False, reports, expected
    if name == "address_index_write":
        # A deferred receiver write also conflicts with the indexed read.
        sites = expected.copy()
        sites["E132", 6, 7] += 1
        shared = len(reports) == 1 or reports[0][2] <= reports[1][2]
        return shared and reports[-1][:2] == (sites, 0), reports, sites

    bounds = ("defer { r.offset++ }", "r.offset++", [("E132", 3, 21), ("E132", 6, 2)])
    reference = {
        "argument_index": ("defer replace(r)", "replace(r)", [("E132", 7, 8), ("E130", 7, 2)]),
        "sibling_argument": ("defer replace(r)", "replace(r)", [("E132", 7, 2)]),
        "text_bound_start": bounds,
        "text_bound_end": bounds,
        "text_address_defer": ("defer { r.n+=1 }", "r.n+=1", []),
    }.get(name)
    if reference is None:
        ok = reports[-1][:2] == (expected, 0) and reports[0] == reports[-1]
        return ok, reports, expected
    delayed, eager, sites = reference
    source = path.read_text()
    if source.count(delayed) != 1:
        raise ValueError(f"{name} needs one deferred write")
    direct = path.parent / "immediate" / path.name
    direct.parent.mkdir(exist_ok=True)
    direct.write_text(source.replace(delayed, eager))
    controls = [check(binary, direct) for binary in binaries]
    ok = reports[-1][:2] == (Counter(sites), 0) and all(report == reports[-1] for report in controls)
    return ok, reports + controls, sites
