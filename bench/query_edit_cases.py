"""Check live query parity across edits and a repeated edit sequence."""
import json

if __package__:
    from .query_client import same, session
else:
    from query_client import same, session


def check_returned_record(qq, cwd):
    # Editing only the returned fields can change the first write in an unchanged caller.
    main = cwd / "main.qq"
    for branch in ("if t: return", "t else return"):
        good = f"""struct Leaf: n uint
Leaf.close(): _ = n
struct Pair: a,b *uint
pick(x,y *Leaf,t bool) Pair:
 {branch} Pair{{b=&y.n,a=&x.n}}
 Pair{{a=&x.n,b=&y.n}}
trial(t bool):
 x Leaf
 y Leaf
 pair=pick(&x,&y,t)
 *pair.a=7
"""
        swapped = good.replace("a=&x.n,b=&y.n", "a=&y.n,b=&x.n")
        main.write_text(good)
        with session(qq, cwd, main.name) as query:
            for edit, codes in ((None, []), (swapped, ["E123"]), (None, ["E123"]), (good, []), (swapped, ["E123"])):
                if edit is not None:
                    main.write_text(edit)
                live, cold = query("c"), query("c", True)
                if live != cold or cold["ok"] != (not codes) or [e["code"] for e in cold.get("errors", [])] != codes:
                    raise AssertionError((branch, codes, live, cold))


def check_incremental_adversarial(qq, cwd):
    """Adversarial stale-cache torture suite (a)-(k) verifying byte-identical JSON vs fresh qq."""
    check_returned_record(qq, cwd)
    main = cwd / "main.qq"
    dep = cwd / "dep.qq"

    base_dep = """import io
import str
import vec

mut _g = 0
struct UnusedTag: a, b uint
struct Res: n uint
Res.close(): _ = n
struct IoRes: n uint
IoRes.close() uses io: io.println("close")
struct Holder: s str, t str, n uint
Holder.bump(): n++
Holder.pick() str: s

foo(x uint) uint: x + 1
touch_res(r *Res): _ = r.n
_priv_eff(x uint) uint: x + 1
pub_eff(x uint) uint: x + 1
same_eff_caller(x uint) uint: _priv_eff(x)
same_res_caller():
 r = Res{1}
 touch_res(&r)
 r.close()
same_hold_caller() uint:
 h = Holder{"hi", "lo", 1}
 v = h.s
 h.bump()
 v.len
same_pick_caller() uint:
 h = Holder{"hi", "lo", 1}
 v = h.pick()
 h.bump()
 v.len
inf_fn(x uint): x + 1
same_inf_caller() uint: inf_fn(1) + 2
inf_err(ok bool):
 if !ok: fail bad
same_err_caller() uint!bad:
 inf_err(false)?
 0
dep_worker(x uint) uint: x + 10
dep_trust(x uint) uint:
 trust { _ = x }
 x + 1
dep_alloc(x uint) uint uses alloc:
 use v = vec.new<uint>()
 v.push(x)
 v.len
"""

    base_main = """import dep
import str
import vec

struct Box: v str, n uint
Box.close(): _ = n

main_eff_caller(x uint) uint: dep.pub_eff(x)
main_res_caller():
 r = dep.Res{1}
 dep.touch_res(&r)
 r.close()
main_hold_caller() uint:
 h = dep.Holder{"hi", "lo", 1}
 v = h.s
 h.bump()
 v.len
main_pick_caller() uint:
 h = dep.Holder{"hi", "lo", 1}
 v = h.pick()
 h.bump()
 v.len
main_inf_caller() uint: dep.inf_fn(1) + 2
main_err_caller() uint!bad:
 dep.inf_err(false)?
 0

borrow_ok(a *uint, b *uint) uint:
 *a + *b

own_target(x uint) uint:
 y = x + 1
 y

root_worker(x uint) uint:
 x + 2

root_trust(x uint) uint:
 trust { _ = x }
 x + 3

root_alloc(x uint) uint uses alloc:
 use v = vec.new<uint>()
 v.push(x)
 v.len

main():
 _ = root_worker(1) + dep.dep_worker(2)
"""
    dep.write_text(base_dep)
    main.write_text(base_main)

    with session(qq, cwd, "main.qq") as query:
        baseline = {}
        assert same(query, "c", "s", "safety", "cost", "refs dep.foo", "impact dep.foo", expected=baseline)["ok"]

        def restore(target, *extra):
            # Restore the exact starting pair and replay the warm requests against its cold answers.
            target.write_text(base_main if target == main else base_dep)
            assert same(query, "c", *extra, expected=baseline)["ok"]

        # (a) Valid -> syntax error -> fixed valid (root AND dep)
        for target, base_src in ((main, base_main), (dep, base_dep)):
            target.write_text(base_src.replace("x + 2" if target == main else "x + 10", "x + ("))
            assert not same(query, "c")["ok"]
            restore(target)

        # (b) Valid -> type error (E116 / E105) -> fixed valid (root AND dep)
        main.write_text(base_main.replace("x + 2", '"bad"'))
        err = same(query, "c", "ownership root_worker", "impact dep.foo", "cost", "safety", "c", "c")
        assert not err["ok"] and err["errors"][0]["code"] == "E116"
        restore(main)
        dep.write_text(base_dep.replace("x + 10", '"bad"'))
        assert same(query, "c")["errors"][0]["code"] == "E116"
        restore(dep)

        # (c) Valid -> ownership/borrow errors (E122, E123, E130, E132) -> fixed valid
        # Return-local-ref E122 via a helper that already returns str
        e122_main = base_main + "\nret_view(s str) str:\n s\n"
        main.write_text(e122_main)
        repaired = {}
        assert same(query, "c", expected=repaired)["ok"]
        main.write_text(e122_main.replace("ret_view(s str) str:\n s",
                                          "ret_view(s str) str:\n b byte[4]\n b[..] as str"))
        err = same(query, "c")
        assert not err["ok"] and any(e["code"] == "E122" for e in err["errors"]), err
        main.write_text(e122_main)
        assert same(query, "c", expected=repaired)["ok"]
        # E123: use-after-close / double-close
        main.write_text(e122_main.replace("own_target(x uint) uint:\n y = x + 1\n y",
                                          "own_target(x uint) uint:\n b = Box{\"a\", x}\n b.close()\n b.close()\n x"))
        err = same(query, "c")
        assert not err["ok"] and any(e["code"] == "E123" for e in err["errors"]), err
        main.write_text(e122_main)
        assert same(query, "c", expected=repaired)["ok"]
        # E130: mutate owner while view borrowed
        main.write_text(e122_main.replace("use v = vec.new<uint>()\n v.push(x)\n v.len",
                                          "use b = str.buf_from(\"a\")\n s = b.as_str()\n b.push(\"c\")\n s.len + x"))
        err = same(query, "c")
        assert not err["ok"] and any(e["code"] == "E130" for e in err["errors"]), err
        main.write_text(e122_main)
        assert same(query, "c", expected=repaired)["ok"]
        # E132: aliasing mutable borrows in same call
        main.write_text(e122_main.replace("own_target(x uint) uint:\n y = x + 1\n y",
                                          "own_target(x uint) uint:\n n = x\n borrow_ok(&n, &n)"))
        err = same(query, "c")
        assert not err["ok"] and any(e["code"] == "E132" for e in err["errors"]), err
        restore(main)

        # (d) Private/dep helper adds io, alloc, mem, state effect -> breaks pure caller in SAME & IMPORTING file
        effect_bodies = (
            ("io", 'io.println("hi")\n x + 1'),
            ("alloc", 'use b = str.buf_new()\n b.push("x")\n x + b.len'),
            ("mem", 'n = x\n p = &n\n p[0]'),
            ("state", '_g = x\n x + 1'),
        )
        for eff_name, body in effect_bodies:
            # Same-file private helper
            dep.write_text(base_dep.replace("_priv_eff(x uint) uint: x + 1", f"_priv_eff(x uint) uint:\n {body}"))
            err = same(query, "c")
            assert not err["ok"] and any(e["code"] == "E105" for e in err["errors"]), (eff_name, "same", err)
            restore(dep)
            # Importing-file caller
            dep.write_text(base_dep.replace("pub_eff(x uint) uint: x + 1", f"pub_eff(x uint) uint:\n {body}"))
            err = same(query, "c")
            assert not err["ok"] and any(e["code"] == "E105" for e in err["errors"]), (eff_name, "import", err)
            restore(dep)

        # (e) Helper starts closing parameter OR mutating non-scalar receiver field -> breaks SAME & IMPORTING callers
        dep.write_text(base_dep.replace("touch_res(r *Res): _ = r.n", "touch_res(r *Res): r.close()"))
        err = same(query, "c")
        assert not err["ok"] and len(err["errors"]) >= 2 and all(e["code"] == "E123" for e in err["errors"]), err
        restore(dep)

        dep.write_text(base_dep.replace("Holder.bump(): n++", 'Holder.bump(): s = "mut"'))
        err = same(query, "c")
        assert not err["ok"] and len(err["errors"]) >= 2 and any(e["code"] == "E130" for e in err["errors"]), err
        restore(dep)

        # (k1) return_field changes from s to conditional s/t -> loses return_field & breaks callers
        dep.write_text(base_dep.replace("Holder.pick() str: s", "Holder.pick() str: if n == 0: s else: t"))
        err = same(query, "c")
        assert not err["ok"] and len(err["errors"]) >= 2 and any(e["code"] == "E130" for e in err["errors"]), err
        restore(dep)

        # (k2) Implicit drop effect added inside helper body (use IoRes -> close uses io)
        dep.write_text(base_dep.replace("pub_eff(x uint) uint: x + 1", "pub_eff(x uint) uint:\n r = IoRes{x}\n r.n"))
        err = same(query, "c")
        assert not err["ok"] and any(e["code"] == "E105" for e in err["errors"]), err
        restore(dep)

        # (k3) Inferred error tag changes (!bad -> !other) -> breaks catch in SAME & IMPORTING callers
        dep.write_text(base_dep.replace("if !ok: fail bad", "if !ok: fail other"))
        err = same(query, "c")
        assert not err["ok"], err
        restore(dep)

        # (f) Inferred return type changes -> breaks SAME & IMPORTING callers (E116)
        dep.write_text(base_dep.replace("inf_fn(x uint): x + 1", 'inf_fn(x uint): "nope"'))
        err = same(query, "c")
        assert not err["ok"] and len(err["errors"]) >= 2 and any(e["code"] == "E116" for e in err["errors"]), err
        restore(dep)

        # (g) Body edit adds & removes call to dep.foo -> impact & refs update immediately (root AND dep)
        before_imp = same(query, "impact dep.foo", expected=baseline)
        before_ref = same(query, "refs dep.foo", expected=baseline)
        main.write_text(base_main.replace("x + 2", "dep.foo(x) + 2"))
        assert same(query, "c")["ok"]
        after_imp = same(query, "impact dep.foo")
        after_ref = same(query, "refs dep.foo")
        assert after_imp != before_imp and after_ref != before_ref
        assert same(query, "impact dep.foo --count")["out"] == before_imp["out"].__len__() + 2  # root_worker + main
        assert same(query, "refs dep.foo --count")["out"] == before_ref["out"].__len__() + 1
        restore(main, "impact dep.foo", "refs dep.foo")

        dep.write_text(base_dep.replace("x + 10", "foo(x) + 10"))
        assert same(query, "c")["ok"]
        assert same(query, "impact dep.foo") != before_imp and same(query, "refs dep.foo") != before_ref
        restore(dep, "impact dep.foo")

        # (h) Body edit adds trust block (both new trust AND 2nd trust in already-trust fn) -> safety updates
        base_safety = same(query, "safety", expected=baseline)
        main.write_text(base_main.replace("x + 2", "trust { _ = x }\n x + 2"))
        assert same(query, "c")["ok"]
        assert same(query, "safety") != base_safety
        restore(main, "safety")

        main.write_text(base_main.replace("trust { _ = x }\n x + 3", "trust { _ = x }\n trust { _ = x + 1 }\n x + 3"))
        assert same(query, "c")["ok"]
        s2 = same(query, "safety")
        assert s2 != base_safety
        restore(main, "safety")

        # (i) Body edit adds a new generic instantiation (vec.new<dep.UnusedTag>()) -> clean fallback
        main.write_text(base_main.replace("use v = vec.new<uint>()\n v.push(x)\n v.len",
                                          "use v = vec.new<uint>()\n v.push(x)\n use t = vec.new<dep.UnusedTag>()\n"
                                          " t.push(dep.UnusedTag{x, 1})\n v.len + t.len"))
        assert same(query, "c", "cost", "cost --fn root_alloc", "ownership root_alloc --full", "safety")["ok"]
        restore(main)

        # (j) Chained edits across root & dep with line shifts; verify ALL query types after each step
        queries = ("s", "x root_worker", "x dep.dep_worker", "refs dep.dep_worker",
                   "impact dep.dep_worker", "ownership root_worker", "ownership root_worker --full",
                   "ownership dep.dep_worker --full", "cost", "cost --fn root_worker", "safety")
        e1 = base_main.replace("x + 2", "\n\n x + 20")
        e2 = e1.replace("x + 20", "x + 200")
        d1 = base_dep.replace("x + 10", "\n\n\n x + 100")
        d2 = d1.replace("x + 100", "x + 1000")
        for target, text in ((main, e1), (main, e2), (dep, d1), (dep, d2), (main, base_main)):
            target.write_text(text)
            assert same(query, "c", *queries)["ok"]
        restore(dep, *queries)

    # Keep raw replies byte-identical to a fresh serve process across edits and restores.
    with session(qq, cwd, "main.qq", raw=True) as query:
        original, joined = {}, {}
        same(query, "c", expected=original)
        for target, text, expected in (
            (main, base_main.replace("x + 2", "\n x + 42"), None),
            (main, base_main.replace("x + 2", "dep.foo(x) + 42"), joined),
            (dep, base_dep.replace("x + 10", "\n x + 77"), None),
            (dep, base_dep, joined),
            (main, base_main, original),
        ):
            target.write_text(text)
            same(query, "c", "s", "x root_worker", "x dep.dep_worker", "refs dep.foo",
                 "impact dep.foo", "ownership root_worker", "ownership root_worker --full",
                 "cost", "cost --fn dep.dep_worker", "safety", expected=expected)

        # A late generic destructor must preserve summaries for later editor checks.
        generic = ("struct Cleanup<T>: item T\nCleanup<T>.close(): _=item\n"
                   "pass_text(s str) str: s\ntext() str:\n b byte[4]\n _=b[..] as str\n ")
        tail = "\nmain():\n g=Cleanup<uint>{1}\n _=g.item\n"
        for value in ('"ok"', 'b[..] as str', '"ok"'):
            main.write_text(generic + f"pass_text({value})" + tail)
            result = json.loads(same(query, "c"))
            if value == '"ok"':
                assert result["ok"]
            else:
                assert [e["code"] for e in result["errors"]] == ["E122"], result
