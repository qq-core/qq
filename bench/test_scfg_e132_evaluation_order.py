"""Check call aliasing when operand uses occur at different points in control flow."""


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
