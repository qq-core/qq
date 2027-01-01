"""Expected receiver origins through optional expressions, bindings and assignments."""

_FLAGS = (
    "x=(*p&1)!=0\n t=(*p&2)!=0\n u=(*p&4)!=0\n k=(*p&8)!=0\n l=(*p&16)!=0\n w=false\n v=false\n d=false\n"
)
_SECOND = " write_flag(&v,(if k: true else: false))\n "
_EIGHT = _FLAGS + " write_flag(&w,(if x: (if t: u else: !u) else: (if t: !u else: u)))\n"
_FULL = _EIGHT + _SECOND
_FILTERED = (
    _EIGHT + " if k {v=true} else {v=false}\n if v: return b.make().read(p)\n"
    " if l {d=true} else {d=false}\n "
)
_BRANCH = _FLAGS + " y=false\n z=true\n r=&y\n write_flag(&w,(if x {r=&z; (if t: u else: !u)} else {r=&y; "
_UNEVEN = _BRANCH + "false}))\n" + _SECOND
_SPLIT = _BRANCH + "(if t: u else: !u)}))\n" + _SECOND
_REDIRECT = (
    "x=*p!=0\n t=*p==1\n u=*p==2\n c=*p==3\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
    " *q=(if x {q=&y; write_flag(&w,(if t: true else: false)); w} else {q=&z; write_flag(&w,u); w})\n"
)

_NESTED = (
    _FLAGS + " m=(*p&32)!=0\n write_flag(&w,(if x: (if t: u else: !u) else: u))\n"
    " if l {if m {d=true} else {d=false}} else {d=false}\n "
)
_LAYERS = (
    _FLAGS + " m=(*p&32)!=0\n e=false\n write_flag(&w,(if x: false else: (if t: u else: !u)))\n"
    " if k {v=true} else {v=false}\n if l {d=true} else {d=false}\n if m {e=true} else {e=false}\n "
)
_COPIED = (
    "x=(*p&1)!=0\n t=(*p&2)!=0\n u=(*p&4)!=0\n y=false\n z=true\n r=&y\n q=&y\n"
    " if x {if t {r=&z; q=&y} else {r=&y; q=&z}} else {if u {r=&z; q=&z} else {r=&y; q=&y}}\n"
    " copy=q\n "
)
OPTIONAL_ROUTES = [
    # An assignment with one live arm keeps the pointer copied inside it.
    ("y=false\n z=true\n r=&y\n copy=&y\n w=false\n out=&w\n q=(if *p!=0: &y else: &z)\n"
     " *out=(if true {copy=q; false} else: true)\n tmp=r\n"
     " if *copy!=*tmp: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_COPIED + "q,copy=(&z,&y)\n if *q!=*copy: return a.make().read(p)\n b.make().read(p)", "a"),
    (_COPIED + "q,copy=(&y,(if t {z=false; &z} else: &z))\n"
     " if *q!=*copy: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_COPIED + "q,copy=(&z,&y)\n if t: *q=false\n if *q!=*copy: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_COPIED + "w=true\n q,copy=(&w,q)\n if *q!=*copy: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_COPIED + "third=copy\n if (*p&8)!=0 {third=q; copy=third} else {third=r; copy=third}\n"
     " if *third!=*copy: return a.make().read(p)\n b.make().read(p)", "b"),
    (_COPIED + "third=copy\n if (*p&8)!=0 {third=q; copy=third} else {third=r; copy=third}\n"
     " if *q!=*copy: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("y=false\n z=true\n r=&y\n s=&z\n r,s=(s,r)\n"
     " if *r!=*s: return a.make().read(p)\n b.make().read(p)", "a"),
    ("y=false\n z=true\n q const *bool=(if *p!=0: &y else: &z)\n r const *bool=&y\n r,q=(q,q)\n"
     " if *r!=*q: return a.make().read(p)\n b.make().read(p)", "b"),
    (_COPIED + "w=true\n r,copy=(q,&w)\n if *r!=*q: return a.make().read(p)\n b.make().read(p)", "b"),
    (_COPIED + "if *q!=*copy&&*r: return a.make().read(p)\n b.make().read(p)", "b"),
    (_COPIED + "w=false\n v=false\n *(if x: &w else: &v)=t\n if *q!=*copy: return a.make().read(p)\n b.make().read(p)", "b"),
    (_COPIED + "w=false\n v=false\n *(if x: &w else: &v)=t\n if w!=v: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_COPIED + "third=copy\n q=&z\n if *copy^*third: return a.make().read(p)\n b.make().read(p)", "b"),
    (_COPIED + "q=&z\n if *q!=*copy&&*r: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_COPIED + "if x {copy=&z} else {q=&y}\n if *q!=*copy: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_COPIED + "if *q in ((if t {q=&y; false} else {q=&z; true}), *q): return a.make().read(p)\n b.make().read(p)", "ab"),
    (_LAYERS + "if x&&w&&!t&&u: return a.make().read(p)\n b.make().read(p)", "b"),
    (_LAYERS + "if !x&&w&&t&&u: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_NESTED + "if x&&w&&!t&&u: return a.make().read(p)\n b.make().read(p)", "b"),
    (_NESTED + "if l&&d!=m: return a.make().read(p)\n b.make().read(p)", "b"),
    (_NESTED + "if !l&&d!=m: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_NESTED.replace("if l {if m {d=true} else {d=false}} else {d=false}",
                     "if !l {d=false} else {if m {d=true} else {d=false}}")
     + "if l&&d!=m: return a.make().read(p)\n b.make().read(p)", "b"),
    (_FILTERED + "if x&&w&&!t&&u: return a.make().read(p)\n b.make().read(p)", "b"),
    (_FILTERED + "if x&&w&&!t&&!u: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_SPLIT + "if *r&&w&&!t&&u: return a.make().read(p)\n b.make().read(p)", "b"),
    (_SPLIT + "if !*r&&w&&!t&&!u: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_UNEVEN + "if l {d=true} else {d=false}\n if !x&&v!=k: return a.make().read(p)\n b.make().read(p)", "b"),
    (_FULL + "if l {d=true} else {d=false}\n if v!=k||d!=l: return a.make().read(p)\n b.make().read(p)", "b"),
    (_FULL + "if l {d=true} else {d=false}\n if v!=d: return a.make().read(p)\n b.make().read(p)", "ab"),
    (_FULL + "write_flag(&d,(if l: true else: false))\n if d!=l: return a.make().read(p)\n b.make().read(p)", "b"),
    (_REDIRECT + " write_flag(&t,(if c: false else: true))\n"
     " if w&&!y&&!z: return a.make().read(p)\n b.make().read(p)", "b"),
    (_REDIRECT + " write_flag(&z,(if c: true else: false))\n"
     " if w&&!y&&!z: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=(*p&1)!=0\n t=(*p&2)!=0\n v=false\n w=false\n write_flag(&v,(if x: true else: false))\n"
     " write_flag(&w,(if t: true else: false))\n write_flag(&v,(if x: true else: false))\n"
     " if w!=t: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=(*p&1)!=0\n k=(*p&2)!=0\n y=false\n z=true\n r=&y\n if x: r=&z\n saved=false\n"
     " t0=(*p&4)!=0\n if t0: saved=true\n t1=(*p&8)!=0\n if t1: saved=true\n"
     " t2=(*p&16)!=0\n if t2: saved=true\n t3=(*p&32)!=0\n if t3: saved=true\n"
     " if k {saved=true} else {saved=false}\n if saved!=k&&*r: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==1\n y=false\n z=true\n r=&y\n if x: r=&z\n saved=false\n"
     " if t {saved=true} else {saved=false}\n if saved!=t&&*r: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==1\n u=*p==0\n w=false\n y=false\n z=true\n r=&y\n"
     " if x {write_flag(&w,(if t: true else: false)); if t {r=&z}}\n"
     " else {write_flag(&w,(if u: true else: false)); r=&z; if u {r=&y}}\n"
     " if *r==w: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n t=*p==1\n u=*p==0\n w=false\n y=false\n z=true\n r=&y\n"
     " if x {write_flag(&w,(if t: true else: false)); if t {r=&z}}\n"
     " else {write_flag(&w,(if u: false else: true)); r=&z; if u {r=&y}}\n"
     " if *r==w: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n t=*p==3\n u=*p==4\n y=false\n z=true\n r=&y\n q=&y\n"
     " if x {if t {r=&z; q=&y} else {r=&y; q=&z}}\n"
     " else {if u {r=&y; q=&z} else {r=&z; q=&y}}\n"
     " if *q==*r: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n u=*p==4\n y=false\n z=true\n r=&y\n q=&y\n"
     " if x {if t {r=&z; q=&y} else {r=&y; q=&z}}\n"
     " else {if u {r=&y; q=&y} else {r=&z; q=&z}}\n"
     " if *q==*r: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=*p==1\n z=*p==2\n r=&y\n if x: r=&z\n "
     "if *r&&!y&&!z: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=*p==1\n z=*p==2\n r=&y\n if x: r=&z\n "
     "if !*r&&y&&z: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=*p==1\n z=*p==2\n r=&y\n if x: r=&z\n "
     "if *r&&!y&&z: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=*p==1\n z=*p==2\n r=&y\n if x: r=&z\n "
     "if !*r&&y&&!z: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=*p==1\n z=*p==2\n r=&y\n if x: r=&z\n q=r\n "
     "if *r!=*q: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=*p==1\n z=*p==2\n r=&y\n if x: r=&z\n q=&y\n if *p==3: q=&z\n "
     "if *r!=*q: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n t=*p==3\n u=*p==4\n v=*p==5\n w=false\n z=true\n r=&w\n"
     " if x {write_flag((if t: &w else: &z),(if u: t else: !t)); r=&w}\n"
     " else {write_flag((if t: &z else: &w),(if u: !t else: t)); r=&z}\n"
     " copy=r\n if u&&v: return b.make().read(p)\n if *copy&&!w&&!z: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n y=false\n z=true\n r=&y\n if x: r=&z\n saved=*r\n if t: x=!x\n"
     " if saved!=*r: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n y=false\n z=true\n r=&y\n if x: r=&z\n saved=false\n if t: saved=true\n"
     " if saved!=*r: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n t=*p==3\n u=*p==4\n v=*p==5\n w=false\n z=true\n r=&w\n"
     " if x {write_flag((if t: &w else: &z),(if v: (if u: t else: !t) else: (if u: !t else: t))); r=&w}\n"
     " else {write_flag((if t: &z else: &w),(if v: (if u: !t else: t) else: (if u: t else: !t))); r=&z}\n"
     " if *r&&!w&&!z: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n u=*p==4\n v=*p==5\n w=false\n y=false\n z=false\n r=&y\n"
     " if x {write_flag(&y,(if t {w=true; false} else {w=false; true})); r=&y}\n"
     " else {*(&z)=(if (if t: u else: v) {w=false; true} else {w=true; false}); r=&z}\n"
     " copy=r\n saved=!*copy\n if saved!=w: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n w=false\n y=false\n z=false\n r=&y\n"
     " if x {write_flag(&y,(if t {w=true; false} else {w=false; true})); r=&y}\n"
     " else {*(&z)=(if t {w=false; true} else {w=true; false}); r=&z}\n"
     " if !*r!=w: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
     " *q=(if x {q=&y; w=t; w} else {q=&z; w=!t; w})\n r=&y\n if x: r=&z\n"
     " copy=r\n value=!*copy\n if value==w: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=*p==3\n w=false\n"
     " *(&w)=(if x {write_flag(&y,mark_and_test(&z)); y} else: mark_and_test(&z))\n"
     " if w==z: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
     " *q=(if x {q=&y; w=t; w} else {q=&z; w=!t; w})\n r=&y\n if x: r=&z\n"
     " if *r!=w: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=false\n w=false\n"
     " *(&w)=(if x {write_flag(&y,mark_and_test(&z)); y} else: mark_and_test(&z))\n"
     " if w||!z: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n y=false\n *(&y)=(if x {t=false; true} else: false)\n"
     " z=false\n write_flag(&z,(if x: false else: true))\n"
     " if y&&z&&!t: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=*p==1\n z=*p==2\n t=*p==3\n w=t\n if t: w=false\n _=w\n v=true\n"
     " *(&v)=(if x: (if y: (if z: !z else: z) else: false) else: false)\n"
     " if v: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
     " *q=(if x {q=&y; w=t; w} else {q=&z; w=!t; w})\n"
     " if (if x: z else: y)^w: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
     " *q=(if x {q=&y; w=t; w} else {q=&z; w=!t; w})\n"
     " if (if x {w=!w; z} else: y)^w: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n t=*p==3\n y=false\n write_flag(&y,(if x {t=false; false} else: true))\n"
     " if y&&x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
     " *q=(if x {q=&y; write_flag(&w,(if t: true else: false)); w} else {q=&z; w})\n"
     " t=false\n if w&&!t: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n r=&w\n"
     " *q=(if x {q=&y; ptr *bool=r; *ptr=x; w} else {q=&z; tmp bool=!x; write_flag(r,tmp); w})\n"
     " if *q||!w: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
     " *q=(if x {q=&y; write_flag(&w,(if t: true else: false)); w} else {q=&z; w})\n"
     " if *q||w&&!t: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
     " *q=(if x {q=&y; write_flag(&w,x); true} else {q=&z; write_flag(&w,!x); true})\n"
     " if *q||!w: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
     " *q=(if x {q=&y; ptr=&w; *ptr=x; w} else {q=&z; ptr=&w; *ptr=!x; w})\n"
     " if *q||!w: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n t=*p==3\n u=*p==4\n v=*p==5\n y=false\n z=false\n q=&y\n if x: q=&z\n"
     " *q=(if t {q=&y; (if u: v else: false)} else {q=&z; (if u: x else: v)})\n"
     " if y&&x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("y=*p!=0\n *(&y)=(if y: !y else: y)\n if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n *q=!false\n"
     " if *q: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n *q=(if x {q=&y; true} else {q=&z; true})\n"
     " if *q: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n w=false\n"
     " *q=(if x {mark(&w); q=&w; true} else {q=&z; true})\n"
     " if *q: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n *q=true\n"
     " if y&&x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n *q=!*q\n"
     " if *q: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=true\n z=false\n q=&y\n if x: q=&z\n *q=(if x {q=&y; true} else {q=&z; false})\n"
     " if y: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n write_flag((if x: &y else: &z),flag)\n"
     " write_flag(&z,y)\n if z&&!x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n"
     " write_flag((if x: &y else: &z),(if flag {x=false; true} else {x=true; false}))\n"
     " if x&&z: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n"
     " write_flag((if x: &y else: &z),(if flag {x=false; true} else {x=true; false}))\n"
     " if y&&!x: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n write_flag((if x: &y else: &z),flag)\n"
     " if y&&!x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n write_flag(value=flag,out=(if x: &y else: &z))\n"
     " if !x&&y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n write_flag((if x: &y else: &z),flag)\n"
     " if !y&&x: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n write_flag((if x: &y else: &z),flag)\n"
     " if y!=x: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=true\n z=false\n q=&y\n if x: q=&z\n"
     " if *q&&x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=true\n z=false\n out=false\n q=&y\n if x: q=&z\n"
     " write_flag(value=(if flag {q=&y; true} else {q=&z; false}),out=&out)\n"
     " if out==*q: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n"
     " if *q: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n if x: y=true\n"
     " write_flag(&z,(if flag {y=true; true} else {y=false; false}))\n"
     " if flag==y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n if x: y=true\n"
     " write_flag(value=(if flag {y=false; true} else {y=true; false}),out=&z)\n"
     " if z==y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n q=&y\n if x: q=&z\n"
     " write_flag(value=x,out=(if flag {x=true; if x: q else: &y} else: &z))\n"
     " if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n"
     " write_flag(value=(if flag {x=false; true} else: false),out=(if x: &y else: &z))\n"
     " if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n q=&y\n if x: q=&z\n"
     " write_flag((if flag: q else: &z),(if x {q=&y; false} else: flag))\n"
     " if z: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=false\n u=false\n v=false\n q=&y\n r=&u\n if x { q=&z; r=&v }\n"
     " write_flag((if !true: q else: r),true)\n if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=true\n z=false\n write_flag(value=x,out=(if x: &y else: &z))\n"
     " if y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n write_flag((if x: &x else: &y),false)\n"
     " if x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n u=false\n v=false\n q=&y\n r=&u\n if x { q=&z; r=&v }\n"
     " write_flag((if flag: q else: r),true)\n if v: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=false\n keep=false\n"
     " write_flag((if flag: &y else: &z),(if x: true else: false))\n"
     " if keep: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=true\n q=&y\n if x: q=&z\n"
     " write_flag(value=x,out=(if flag: q else: &y))\n if z: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n flag=*p==2\n y=false\n z=true\n q=&y\n if x: q=&z\n"
     " write_flag((if flag: q else: &y),x)\n if y: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=false\n if x: y=true\n finish(&y,x)\n if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n q=&x\n if x: q=&y\n write_flag(out=q,value=!*q)\n if x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n if x: y=true\n set_if(&y,x)\n if x==y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n if x: y=true\n keep_last(&y,x)\n if x==y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=true\n q=&y\n if x: q=&z\n write_flag(value=x,out=q)\n if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n z=true\n q=&y\n if x: q=&z\n v=false\n if *p==2: v=true\n"
     " write_flag(q,v)\n if z: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=false\n if x: y=true\n z=y\n if z==x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n if x: y=true\n q=&y\n z=!*q\n x=false\n if z==x: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("y=false\n z=false\n q=&y\n if *p==0: mark(&z)\n write_flag(q)\n if y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("y=false\n z=false\n if *p==0: mark(&z)\n if z: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("y=false\n z=true\n q=&y\n if *p==1: q=&z\n write_flag(q,false)\n if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("y=false\n z=true\n q=&y\n if *p==1: q=&z\n *q=false\n if z: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("y=false\n z=false\n q=&y\n write_flag(q,(if *p==0 { mark(&z); true } else: true))\n if y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n if x: y=true\n write_flag(&y,!x)\n if x!=y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("y=true\n flip_flag(&y,*p!=0)\n if y: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=true\n if x: y=false\n q=&y\n if *q in (x,!x): return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n if x: y=true\n if (!x)&y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n if x: y=true\n if y in ((if x { y=false; false } else { y=true; true }), true): return 0\n"
     " if !y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("y=false\n z=false\n q=&y\n r=q\n q=&z\n write_flag(r,true)\n write_flag(q,false)\n if y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n if x: write_flag(&y,true)\n match x:\n  true: return 0\n if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n q=&y\n if x: write_flag(q,true)\n if *q: return 0\n if x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n if x: y=true\n q=&y\n match *q:\n  false: return 0\n  _: _=x\n if x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n z=false\n if x: y=true\n q=&y\n if *p==1: q=&z\n if x==*q: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=false\n if x: y=true\n if x&&!y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n if x: y=true\n q=&y\n"
     " if y in ((if *p==0 { write_flag(q,false); true } else { write_flag(q,true); false }), y): return a.make().read(p)\n b.make().read(p)", "a"),
    ("y=false\n write_flag(value=true,out=&y)\n if y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("y=false\n if *p==0: write_flag(&y,true)\n if y: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=false\n if x: y=true\n if y in ((if x { y=false; false } else { y=true; true }), y): return a.make().read(p)\n b.make().read(p)", "b"),
    ("y=false\n q=&y\n *q=true\n if *q: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n if x: y=true\n if y==x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n if x: y=true\n if y in ((if x { y=false; false } else: true), y): return a.make().read(p)\n b.make().read(p)", "ab"),
    ("y=false\n z=false\n trust { *((if *p==0 { y=false; &y } else { y=false; &z }) as *byte)++ }\n if y: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("y=false\n z=false\n q=&y\n q=&z\n *q=true\n if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n if x: y=true\n if y^x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n y=false\n if x: y=true\n y=false\n if y^x: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x=*p!=0\n y=true\n if x: y=false\n if y^x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n if x: y=true\n if *p==2: y=false\n if y^x: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("y=false\n q *bool=&y\n *q=true\n if y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n q=&y\n match x:\n  true: *q=true\n  false: y=true\n if y: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n y=false\n z=false\n q=&y\n if x: q=&z\n *q=true\n if y: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("w=[false,true]\n for i,x in w if x:\n  if i==1: return a.make().read(p)\n  return 0\n 0", "a"),
    ("x=false\n for i..(if true { x=true; 2 } else: 2) if (if x { x=false; false } else: true): return a.make().read(p)+i\n 0", "a"),
    ("x=*p!=0\n match x:\n  true: return 0\n  _: _=x\n if x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n if x&&(if *p==1 { x=false; true } else: false):\n  if x: return a.make().read(p)\n  return b.make().read(p)\n c.make().read(p)", "bc"),
    ("x=false\n if *p==0 { defer { x=true } }\n else: x=true\n if x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=false\n defer { if x: _=a.make().read(p) }\n x=true\n defer { x=false }\n 0", ""),
    ("x=false\n defer { if x: _=a.make().read(p) }\n x=true\n return 0", "a"),
    ("x ?uint=none\n defer { _=x ?? a.make().read(p) }\n x=1\n 0", ""),
    ("x=false\n defer { if x: _=a.make().read(p) }\n x=true\n _=(none as ?uint)?\n x=false\n 0", "a"),
    ("x=*p!=0\n match x:\n  true: return 0\n if x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n match x:\n  false: return 0\n  _: x=false\n if x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n if x: return 0\n if x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n if !x: return 0\n if x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n if x||!x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=*p!=0\n if x: x=false\n if x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=true\n if (trust { *p!=0 })|x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=false\n trust { x=true }\n if x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=true\n match 1:\n  1: if x: return a.make().read(p)\n  _: return 0\n b.make().read(p)", "a"),
    ("x ?uint=none\n match *p:\n  1: x=1\n  _: x=2\n x ?? b.make().read(p)", ""),
    ("x ?uint=none\n match *p:\n  1: x=1\n  _: x=none\n x ?? b.make().read(p)", "b"),
    ("x=true\n if x^true: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=false\n if x&(a.make().read(p)!=0): return b.make().read(p)\n c.make().read(p)", "ac"),
    ("x=true\n if x|(a.make().read(p)!=0): return b.make().read(p)\n c.make().read(p)", "ab"),
    ("x=false\n if x|(if true { x=true; false } else: true): return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=false\n x|=(if true { x=true; false } else: false)\n if x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=true\n x|=false\n if x: return a.make().read(p)\n b.make().read(p)", "a"),
    ("x=true\n x^=true\n if x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=*p!=0\n x&=false\n if x: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x=false\n x,n=if true { x=true; (false,1) } else: (true,2)\n if x: return a.make().read(p)\n b.make().read(p)+n", "b"),
    ("x=true\n x,n=if *p==1: (false,1) else: (true,2)\n if x: return a.make().read(p)\n b.make().read(p)+n", "ab"),
    ("x ?uint=1\n if false: x=none\n x ?? a.make().read(p)", ""),
    ("x ?uint=1\n if true: return x ?? a.make().read(p)\n b.make().read(p)", ""),
    ("x ?uint=1\n if *p!=0: return 0\n x ?? a.make().read(p)", ""),
    ("x ?uint=1\n if *p!=0: x=none\n x ?? a.make().read(p)", "a"),
    ("x ?uint=none\n if *p!=0: x=2\n else: x=1\n x ?? a.make().read(p)", ""),
    ("x ?uint=none\n if *p!=0 {x=2; return 0}\n x ?? a.make().read(p)", "a"),
    ("x ? ?uint=1 as ?uint\n if y=x: return y ?? a.make().read(p)\n b.make().read(p)", ""),
    ("x ? ?uint=none as ?uint\n if y=x: return y ?? a.make().read(p)\n b.make().read(p)", "a"),
    ("if (false as ?bool) ?? true: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x ?bool=false\n if y=x: if y: return a.make().read(p)\n b.make().read(p)", "b"),
    ("x ?bool=false\n if *p!=0: x=true\n if x ?? true: return a.make().read(p)\n b.make().read(p)", "ab"),
    ("x ?uint=1\n x??=a.make().read(p)\n b.make().read(p)", "b"),
    ("x ?uint=none\n x??=trust { return 0; 3 }\n b.make().read(p)", ""),
    ("x=present(p)\n x??=a.make().read(p)\n x??=b.make().read(p)\n c.make().read(p)", "ac"),
    ("x ?uint=1\n x=none\n x??=a.make().read(p)\n b.make().read(p)", "ab"),
    ("x ?uint=1\n q=&x\n *q=none\n x??=a.make().read(p)\n b.make().read(p)", "ab"),
    ("x ?uint=2\n other ?uint=none\n to=&other\n g=Clear{&x}\n g=Clear{to}\n x??=a.make().read(p)\n b.make().read(p)", "ab"),
    ("x ? ?bool=none\n x??=none as ?bool\n _=(x?)?\n b.make().read(p)", ""),
    ("x ? ? ?bool=none\n x??=none as ?bool\n _=(x?)?\n b.make().read(p)", "b"),
    ("x ? ? ?bool=none\n x??=none as ? ?bool\n _=(x?)?\n b.make().read(p)", ""),
    ("x ? ?bool=none\n x??=true as ?bool\n if f=x? { _=f; return a.make().read(p) }\n b.make().read(p)", "a"),
    ("_=(trust { _=a.make().read(p); none as ?uint })?\n b.make().read(p)", "a"),
    ("_=((none as ?bool) as ? ?bool)?\n b.make().read(p)", "b"),
    ("_=(((none as ?bool) as ? ?bool)?)?\n b.make().read(p)", ""),
    ("((b.make() as ?b.R) ?? a.make()).read(p)", "b"),
    ("(((b.make() as ?b.R) as ?b.R) ?? a.make()).read(p)", "b"),
    ("if f=none as ?bool { _=f; return a.make().read(p) }\n b.make().read(p)", "b"),
    ("if f=(none as ?bool) as ? ?bool { _=f; return a.make().read(p) }\n b.make().read(p)", "a"),
    ("if f=((none as ?bool) as ? ?bool) ?? (true as ?bool) { _=f; return a.make().read(p) }\n b.make().read(p)", "b"),
    ("_=((present(p)?) as ?uint) ?? a.make().read(p)\n b.make().read(p)", "b"),
    ("v=b.make() as ?b.R else return a.make().read(p)\n v.read(p)", "b"),
    ("if v=b.maybe(p) as ?b.R: return v.read(p)\n a.make().read(p)", "ab"),
    ("r=b.make()\n while f=false as ?bool { _=f; r=c.make(); break }\n r.read(p)", "c"),
    ("((b.maybe(p) as ?b.R) ?? a.make()).read(p)", "ab"),
    ("((trust { v=b.maybe(p); v }) ?? b.make()).read(p)", "b"),
    ("((if *p!=0: b.maybe(p) else: none) ?? a.make()).read(p)", "ab"),
    ("(none ?? b.make()).read(p)", "b"),
    ("_=none ?? (trust { return 0; 1 })\n b.make().read(p)", ""),
    ("(b.maybe(p) ?? (trust { return 0; a.make() })).read(p)", "b"),
    # A fallback can reassign the local that supplied the left operand.
    ("r=b.maybe(p)\n (r ?? (trust { r=c.maybe(p); a.make() })).read(p)", "ab"),
    ("r=b.maybe(p)\n r??=a.make()\n if s=r: return s.read(p)\n 0", "ab"),
    ("r ?b.R=none\n r??=a.make()\n if s=r: return s.read(p)\n 0", "a"),
    ("r=b.maybe(p)\n r??=trust { return 0; a.make() }\n if s=r: return s.read(p)\n 0", "b"),
    ("r=b.make()\n x=present(p)\n x??=if true {r=a.make(); 3} else: 2\n r.read(p)", "ab"),
    ("r=b.make()\n x=present(p)\n x??=trust {r=a.make(); return 0; 3}\n r.read(p)", "b"),
]
