"""Parallel value and worker fixtures for the ThreadSanitizer runner."""

if __package__:
    from .tsan_cases import TsanCase
else:
    from tsan_cases import TsanCase


PARALLEL_CASES = [
    TsanCase(
        name="chan_mpmc_aba_owning",
        description="Vyukov MPMC Chan<str.Buf> cap=8 ABA storm + try_send/shutdown/close drain",
        code="""import std/sync
import std/str

make_msg(id uint) str.Buf uses alloc:
 b = str.buf_new()
 b.push("aba-msg:")
 b.push_u64(id)
 b.push(":")
 if (id & 3) == 0:
  b.push("heap-growth-padding-0123456789abcdef0123456789abcdef0123456789abcdef")
 else:
  b.push("ok")
 b

parse_msg_id(s str) uint uses panic:
 assert(str.starts_with(s, "aba-msg:"))
 rest = s[8..]
 colon = str.index_of_byte(rest, ':') else trap()
 id = str.parse_u64(rest[..colon]) !_: trap()
 id

struct MpmcArg:
 ch *sync.Chan<str.Buf>
 base uint
 count uint
 recv_cnt *sync.Atomic
 recv_sum *sync.Atomic

mpmc_prod(raw uint) uses alloc mem sync panic:
 a = raw as *MpmcArg
 for i..a.count:
  ok = a.ch.send(make_msg(a.base + i))
  assert(ok)

mpmc_cons(raw uint) uses alloc mem sync panic:
 a = raw as *MpmcArg
 lc uint = 0
 ls uint = 0
 while a.ch.recv() as msg:
  id = parse_msg_id(msg.as_str())
  lc += 1
  ls += id
 _ = a.recv_cnt.add(lc)
 _ = a.recv_sum.add(ls)

blocked_buf_sender(raw uint) uses alloc mem sync panic:
 ch = raw as *sync.Chan<str.Buf>
 assert(!ch.send(make_msg(99999)))

wait_empty_recver(raw uint) uses alloc mem sync panic:
 ch = raw as *sync.Chan<str.Buf>
 msg = ch.recv() else trap()
 assert(parse_msg_id(msg.as_str()) == 4242)

main() uses alloc io mem sync panic:
 // 1. Power-of-2 cap=8 Vyukov MPMC ABA wrap-around storm: 3 producers x 300 = 900 str.Buf owners
 ch = sync.chan<str.Buf>(8)
 cnt = sync.atomic(0)
 sum = sync.atomic(0)
 p0 = MpmcArg{ch=&ch base=1 count=300 recv_cnt=&cnt recv_sum=&sum}
 p1 = MpmcArg{ch=&ch base=301 count=300 recv_cnt=&cnt recv_sum=&sum}
 p2 = MpmcArg{ch=&ch base=601 count=300 recv_cnt=&cnt recv_sum=&sum}
 trust:
  c0 = sync.spawn(mpmc_cons, (&p0) as uint) !_: trap()
  c1 = sync.spawn(mpmc_cons, (&p1) as uint) !_: trap()
  c2 = sync.spawn(mpmc_cons, (&p2) as uint) !_: trap()
  pr0 = sync.spawn(mpmc_prod, (&p0) as uint) !_: trap()
  pr1 = sync.spawn(mpmc_prod, (&p1) as uint) !_: trap()
  pr2 = sync.spawn(mpmc_prod, (&p2) as uint) !_: trap()
  _ = pr0.join(); _ = pr1.join(); _ = pr2.join()
  ch.shutdown()
  _ = c0.join(); _ = c1.join(); _ = c2.join()
 assert(cnt.load() == 900 && sum.load() == 405450 && ch.is_closed())
 ch.close()

 // 2. Non-power-of-2 cap=5 modulo path with 2 producers x 150, 2 consumers
 ch5 = sync.chan<str.Buf>(5)
 cnt5 = sync.atomic(0)
 sum5 = sync.atomic(0)
 q0 = MpmcArg{ch=&ch5 base=1 count=150 recv_cnt=&cnt5 recv_sum=&sum5}
 q1 = MpmcArg{ch=&ch5 base=151 count=150 recv_cnt=&cnt5 recv_sum=&sum5}
 trust:
  rc0 = sync.spawn(mpmc_cons, (&q0) as uint) !_: trap()
  rc1 = sync.spawn(mpmc_cons, (&q1) as uint) !_: trap()
  rp0 = sync.spawn(mpmc_prod, (&q0) as uint) !_: trap()
  rp1 = sync.spawn(mpmc_prod, (&q1) as uint) !_: trap()
  _ = rp0.join(); _ = rp1.join()
  ch5.shutdown()
  _ = rc0.join(); _ = rc1.join()
 assert(cnt5.load() == 300 && sum5.load() == 45150)
 ch5.close()

 // 3. try_send rejection cleanup + blocked senders woken by shutdown + close() unread owner drain
 q = sync.chan<str.Buf>(4)
 for k in 1..=4: assert(q.send(make_msg(k)))
 for k in 10..110: assert(!q.try_send(make_msg(k)))
 trust:
  bs0 = sync.spawn(blocked_buf_sender, (&q) as uint) !_: trap()
  bs1 = sync.spawn(blocked_buf_sender, (&q) as uint) !_: trap()
  while q.wait_full.load() < 2: _ = 0
  q.shutdown()
  _ = bs0.join(); _ = bs1.join()
 assert(!q.try_send(make_msg(777)))
 first = q.recv() else trap()
 assert(parse_msg_id(first.as_str()) == 1)
 // Leave 3 unread heap-allocated str.Buf owners for q.close() to drop
 q.close()

 // 4. Forced _wait_empty condvar sleep + wake transferring a heap str.Buf owner
 qe = sync.chan<str.Buf>(2)
 trust:
  er = sync.spawn(wait_empty_recver, (&qe) as uint) !_: trap()
  while qe.wait_empty.load() == 0: _ = 0
  assert(qe.send(make_msg(4242)))
  _ = er.join()
 qe.close()
 puts("OK")
""",
    ),
    TsanCase(
        name="pool_par_for_storm",
        description="Pool(4) + repeated & nested par_for + owning Pool move-while-active drain",
        code="""import std/sync
import std/par
import std/vec

struct FillCtx:
 ptr *uint
 round uint
 seen *sync.Atomic

fill_range(lo, hi, raw uint) uses mem sync:
 c = raw as *FillCtx
 for i in lo..hi:
  c.ptr[i] = i * 3 + c.round
 _ = c.seen.add(hi - lo)

struct NestCtx:
 pool *sync.Pool
 grid *uint
 cols uint
 done *sync.Atomic

struct RowCtx:
 row_ptr *uint
 row_idx uint

fill_row(lo, hi, raw uint) uses mem sync:
 r = raw as *RowCtx
 for j in lo..hi:
  r.row_ptr[j] = r.row_idx * 1000 + j

nest_outer(lo, hi, raw uint) uses mem sync:
 nc = raw as *NestCtx
 for row in lo..hi:
  rc = RowCtx{row_ptr=&nc.grid[row * nc.cols] row_idx=row}
  sync.par_for(nc.pool, nc.cols, fill_row, (&rc) as uint)
  _ = nc.done.inc()

struct GateCtx:
 started sync.Atomic
 gate sync.Atomic
 finished sync.Atomic

gate_job(raw uint) uses mem sync:
 g = raw as *GateCtx
 _ = g.started.inc()
 while g.gate.load() == 0: _ = 0
 _ = g.finished.inc()

inc_job(raw uint) uses mem sync:
 a = raw as *sync.Atomic
 _ = a.inc()

move_pool(p sync.Pool) sync.Pool: p

sq(x uint) uint: x * x

slow_sq(x uint) uint uses io sync:
 sleep_ns(2_000_000)
 x * x

main() uses alloc io mem sync panic:
 // 1. Repeated par_for across tiny, unaligned, and large sizes on Pool(4)
 p = sync.pool_new(4) !_: trap()
 sizes uint[8] = [1, 2, 3, 7, 16, 257, 4097, 20000]
 for rnd in 1..=3:
  for s_i..8:
   n = sizes[s_i]
   buf = vec.zeros<uint>(n)
   seen = sync.atomic(0)
   ctx = FillCtx{ptr=trust { buf.ptr } round=rnd seen=&seen}
   sync.par_for(&p, n, fill_range, (&ctx) as uint)
   assert(seen.load() == n)
   for i..n:
    assert(buf[i] == i * 3 + rnd)

 // 2. Nested par_for stress (exercises ParState linked list under contention)
 rows uint = 12
 cols uint = 500
 grid = vec.zeros<uint>(rows * cols)
 done = sync.atomic(0)
 nctx = NestCtx{pool=&p grid=trust { grid.ptr } cols=cols done=&done}
 sync.par_for(&p, rows, nest_outer, (&nctx) as uint)
 assert(done.load() == rows)
 for r..rows:
  for c..cols:
   assert(grid[r * cols + c] == r * 1000 + c)
 p.close()

 // 3. Owning Pool move-while-active + par_for + par.join + scope-exit drain
 gctx = GateCtx{started=sync.atomic(0) gate=sync.atomic(0) finished=sync.atomic(0)}
 normal_done = sync.atomic(0)
 par_seen = sync.atomic(0)
 if true:
  p1 = sync.pool_new(4) !_: trap()
  assert(trust { p1.submit(gate_job, (&gctx) as uint) })
  assert(trust { p1.submit(gate_job, (&gctx) as uint) })
  while gctx.started.load() < 2: _ = 0
  for _..16: assert(trust { p1.submit(inc_job, (&normal_done) as uint) })
  // Move owning Pool twice while 2 workers are actively spinning inside PoolState!
  p2 = p1
  p3 = move_pool(p2)
  assert(p3.size() == 4)
  mbuf = vec.zeros<uint>(1000)
  mctx = FillCtx{ptr=trust { mbuf.ptr } round=9 seen=&par_seen}
  sync.par_for(&p3, 1000, fill_range, (&mctx) as uint)
  assert(par_seen.load() == 1000 && mbuf[999] == 999 * 3 + 9)
  ja, jb = par.join(&p3, slow_sq, 23, sq, 29)
  assert(ja == 529 && jb == 841)
  gctx.gate.store(1)
  // Scope exit drains and joins p3 automatically
 assert(gctx.finished.load() == 2 && normal_done.load() == 16)
 puts("OK")
""",
    ),
    TsanCase(
        name="par_go_scope_map_shared",
        description="std/par: go, go_void, Scope, map(const []T), Shared<T>, SharedLock<T>, OneShot",
        code="""import std/sync
import std/par
import std/str
import std/vec

make_tagged_buf(x uint) str.Buf uses alloc:
 b = str.buf_new()
 b.push("go:")
 b.push_u64(x)
 b

struct VoidArg:
 ctr par.Shared<sync.Atomic>
 out par.OneShot<uint>

void_worker(a VoidArg) uses alloc sync panic:
 _ = a.ctr.as_ref().add(7)
 _ = a.out.send(42)

struct ScopeArg:
 ctr par.Shared<sync.Atomic>
 n uint

scope_worker(a ScopeArg) uses alloc sync:
 for _..a.n: _ = a.ctr.as_ref().inc()

struct ShReadArg:
 sh par.Shared<vec.Vec<uint>>
 sum par.Shared<sync.Atomic>

sh_read_worker(a ShReadArg) uses alloc sync panic:
 acc uint = 0
 for i..600:
  c1 = a.sh.clone()
  c2 = c1.clone()
  acc += c1.as_ref().get(i & 31)
  acc += c2.as_ref().get((i + 7) & 31)
 _ = a.sum.as_ref().add(acc)

struct TakeArg:
 bar par.SharedLock<uint>
 sh par.Shared<str.Buf>
 winners par.Shared<sync.Atomic>

wait_for_four(bar *par.SharedLock<uint>) uses alloc sync:
 bar.mutate(|n| { *n += 1 })
 bar.wait_while(|n| *n < 4)

take_last_worker(a TakeArg) uses alloc sync panic:
 wait_for_four(&a.bar)
 if v = a.sh.take_last():
  assert(v.as_str() == "last-owner-payload")
  _ = a.winners.as_ref().inc()

struct ShLockArg:
 buf_lk par.SharedLock<str.Buf>
 num_lk par.SharedLock<uint>
 swap_lk par.SharedLock<str.Buf>
 tid uint

shlock_worker(a ShLockArg) uses alloc sync panic:
 for _..300:
  g = a.buf_lk.lock()
  g.as_mut().push("abcd")
  g.close()
  gn = a.num_lk.lock()
  gn.set(gn.get() + 1)
  gn.close()
 for k..80:
  b = str.buf_new()
  b.push("tid:")
  b.push_u64(a.tid)
  b.push(":")
  b.push_u64(k)
  a.swap_lk.set(b)

struct OsRecvArg:
 os par.OneShot<str.Buf>
 wins par.Shared<sync.Atomic>
 nones par.Shared<sync.Atomic>

os_recv_worker(a OsRecvArg) uses alloc sync panic:
 if msg = a.os.recv():
  assert(msg.as_str() == "oneshot-winner")
  _ = a.wins.as_ref().inc()
 else:
  _ = a.nones.as_ref().inc()

os_send_worker(os par.OneShot<str.Buf>) uses alloc sync panic:
 b = str.buf_new()
 b.push("oneshot-winner")
 assert(os.send(b))

sq_plus1(x uint) uint: x * x + 1

main() uses alloc io sync panic:
 // 1. par.go (claimed + unclaimed owner drop) and par.go_void
 f = par.go(make_tagged_buf, 1234) !_: trap()
 res = f.join()
 assert(res.as_str() == "go:1234")
 if true:
  _unclaimed = par.go(make_tagged_buf, 5678) !_: trap()
 vctr = par.shared(sync.atomic(0))
 vos = par.oneshot<uint>()
 tv = par.go_void(void_worker, VoidArg{ctr=vctr.clone() out=vos.clone()}) !_: trap()
 assert((vos.recv() ?? 0) == 42)
 _ = tv.join()
 assert(vctr.as_ref().load() == 7)

 // 2. Scope.go + Scope.wait + reuse + scope-exit join
 sctr = par.shared(sync.atomic(0))
 if true:
  sc = par.scope()
  for _..4: sc.go(scope_worker, ScopeArg{ctr=sctr.clone() n=250}) !_: trap()
  sc.wait()
  assert(sctr.as_ref().load() == 1000)
  for _..4: sc.go(scope_worker, ScopeArg{ctr=sctr.clone() n=250}) !_: trap()
 assert(sctr.as_ref().load() == 2000)

 // 3. par.map over const []T (scalar + owning str.Buf overwrite)
 p = sync.pool_new(4) !_: trap()
 src = vec.with_cap<uint>(512)
 dst = vec.zeros<uint>(512)
 for i..512: src.push(i + 1)
 ro const []uint = src.as_slice()
 par.map<uint, uint>(&p, ro, dst.as_slice(), sq_plus1)
 assert(dst[0] == 2 && dst[511] == 512 * 512 + 1)

 obufs = vec.with_cap<str.Buf>(128)
 for i..128:
  old = str.buf_new()
  old.push("stale-")
  old.push_u64(i)
  obufs.push(old)
 ro_small const []uint = src[..128]
 par.map<uint, str.Buf>(&p, ro_small, obufs.as_slice(), make_tagged_buf)
 assert(obufs[0].as_str() == "go:1" && obufs[127].as_str() == "go:128")
 p.close()

 // 4. Shared<T> concurrent clone/read/drop refcount stress + take_last race
 v = vec.with_cap<uint>(32)
 for i..32: v.push(i + 1)
 sh = par.shared(v)
 rsum = par.shared(sync.atomic(0))
 if true:
  sc = par.scope()
  for _..4: sc.go(sh_read_worker, ShReadArg{sh=sh.clone() sum=rsum.clone()}) !_: trap()
 assert(sh.strong_count() == 1 && rsum.as_ref().load() > 0)

 lb = str.buf_new()
 lb.push("last-owner-payload")
 sh_last = par.shared(lb)
 bar = par.shared_lock<uint>(0)
 lwins = par.shared(sync.atomic(0))
 if true:
  sc = par.scope()
  for _..3: sc.go(take_last_worker, TakeArg{bar=bar.clone() sh=sh_last.clone() winners=lwins.clone()}) !_: trap()
  wait_for_four(&bar)
  if last = sh_last.take_last():
   assert(last.as_str() == "last-owner-payload")
   _ = lwins.as_ref().inc()
 assert(lwins.as_ref().load() == 1 && sh_last.strong_count() == 0)

 // 5. SharedLock<T> concurrent writes & owning set() swaps
 blk = par.shared_lock(str.buf_new())
 nlk = par.shared_lock<uint>(0)
 slk = par.shared_lock(str.buf_new())
 if true:
  sc = par.scope()
  for tid..4: sc.go(shlock_worker, ShLockArg{buf_lk=blk.clone() num_lk=nlk.clone() swap_lk=slk.clone() tid=tid}) !_: trap()
 assert(blk.strong_count() == 1 && nlk.strong_count() == 1 && slk.strong_count() == 1)
 bg = blk.lock()
 assert(bg.as_mut().len == 4 * 300 * 4)
 bg.close()
 assert(nlk.get() == 1200)
 sg = slk.lock()
 assert(str.starts_with(sg.as_mut().as_str(), "tid:"))
 sg.close()

 // 6. OneShot<str.Buf> multi-receiver wake/transfer + multi-receiver close wakeup
 for _..20:
  os = par.oneshot<str.Buf>()
  wins = par.shared(sync.atomic(0))
  nones = par.shared(sync.atomic(0))
  if true:
   sc = par.scope()
   for _..3: sc.go(os_recv_worker, OsRecvArg{os=os.clone() wins=wins.clone() nones=nones.clone()}) !_: trap()
   sc.go(os_send_worker, os) !_: trap()
  assert(wins.as_ref().load() == 1 && nones.as_ref().load() == 2)

 for _..20:
  os = par.oneshot<str.Buf>()
  wins = par.shared(sync.atomic(0))
  nones = par.shared(sync.atomic(0))
  if true:
   sc = par.scope()
   for _..3: sc.go(os_recv_worker, OsRecvArg{os=os.clone() wins=wins.clone() nones=nones.clone()}) !_: trap()
   os.close()
  assert(wins.as_ref().load() == 0 && nones.as_ref().load() == 3)
 puts("OK")
""",
    ),
]
