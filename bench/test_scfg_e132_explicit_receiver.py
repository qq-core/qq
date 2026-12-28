"""Check that a scalar argument completes before using an explicit self operand."""


def explicit_receivers():
    if __package__:
        from .cases.evaluation import CASES
    else:
        from cases.evaluation import CASES

    fixture, = (case for case in CASES if case.name == "call_explicit_receiver")
    yield "explicit_receiver", fixture.code, False
    prefix = """struct Box: seq uint
bump(b *Box) uint { b.seq++; b.seq }
"""
    yield "explicit_receiver_same", prefix + """pair(a,b *Box,n uint): a.seq=b.seq+n
Box.run(): pair(self,self,bump(self))
""", [("E132", 4, 12)]
    yield "explicit_receiver_child", prefix + """pair(a *Box,b *uint,n uint): a.seq=*b+n
Box.run(): pair(self,&self.seq,bump(self))
""", [("E132", 4, 12)]
    yield "explicit_receiver_retained", prefix + """ref(b *Box) *uint: &b.seq
put(b *Box,n *uint): b.seq=*n
Box.run(): put(self,ref(self))
""", (12,)
    yield "explicit_receiver_replacement", prefix + """replace(b *Box) uint { *b=Box{4}; 1 }
put(b *Box,n uint): b.seq+=n
Box.run(): put(self,replace(self))
""", (12,)
    yield "explicit_receiver_projected_replace", """struct Item: n uint
Item.add(n uint): self.n+=n
struct Box: item Item
replace(b *Box) uint { b.item=Item{4}; 1 }
Box.run(): self.item.add(replace(self))
""", (12,)

    yield "explicit_receiver_local_name", """struct Box: n uint
step(self *Box,n uint) uint { self.n+=n; self.n }
bump(b *Box,n uint) uint: step(b,n)
put(b *Box,n uint): b.n+=n
Box.run(): put(self,bump(self,1))
""", False

    yield "explicit_receiver_nested", """struct Item: n uint
Item.add(n uint): self.n+=n
struct Box: seq,other uint,item Item
bump(b *Box,n uint) uint { b.seq+=n; b.seq }
put(b *Box,n uint): b.seq+=n
read(b *Box) uint: b.other
Box.run(c bool):
 put(self,bump(self,self.other))
 put(self,bump(self,read(self)))
 self.item.add(bump(self,self.seq))
 put(self,bump(self,if c: self.seq else: self.other))
 put(self,bump(self,self.seq+self.other))
""", [("E132", line, 2) for line in range(8, 13)]
