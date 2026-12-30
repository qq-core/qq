"""Atomic and synchronization fixtures for the ThreadSanitizer runner."""

from dataclasses import dataclass


@dataclass(frozen=True)
class TsanCase:
    name: str
    description: str
    code: str
    expect_tsan_race: bool = False
    timeout_s: float = 30.0


SYNC_CASES = [
    TsanCase(
        name="tsan_selftest_race",
        description="Intentional cross-thread heap data race probe (MUST trigger TSan)",
        expect_tsan_race=True,
        code="""import std/sync

struct RaceCtx:
 cell *uint
 ready sync.Atomic
 go sync.Atomic

racer_write(raw uint) uses mem sync:
 ctx = raw as *RaceCtx
 ctx.ready.store(1)
 while ctx.go.load() == 0: _ = 0
 for r in 1..=20000:
  *(ctx.cell) = r

main() uses alloc io mem sync panic:
 cell = trust { alloc(8) as *uint }
 trust { *cell = 0 }
 ctx = RaceCtx{cell=cell ready=sync.atomic(0) go=sync.atomic(0)}
 t = trust { sync.spawn(racer_write, (&ctx) as uint) !_: trap() }
 while ctx.ready.load() == 0: _ = 0
 ctx.go.store(1)
 acc uint = 0
 for r in 1..=20000:
  acc += trust { *cell }
  trust { *cell = r ^ 1 }
 _ = t.join()
 final = trust { *cell }
 trust { free(cell as *byte) }
 if acc == 0xffffffff_ffffffff && final == 0xffffffff_ffffffff: puts("NO")
 puts("OK")
""",
    ),
    TsanCase(
        name="atomic_ordering_cas",
        description="4-thread CAS storm (4x20k) + acq/rel visibility handoff + Once",
        code="""import std/sync

struct CasArg:
 ctr *sync.Atomic
 delta *sync.Atomic
 once *sync.Once
 inits *sync.Atomic
 init_val *uint

cas_worker(raw uint) uses mem sync panic:
 a = raw as *CasArg
 if a.once.begin():
  *(a.init_val) = 0x1234_5678
  _ = a.inits.inc()
  a.once.finish()
 assert(*(a.init_val) == 0x1234_5678)
 for _..20000:
  while true:
   cur = a.ctr.load()
   if a.ctr.cas(cur, cur + 1) == cur: break
 for _..250:
  _ = a.delta.add(3)
  _ = a.delta.sub(3)

struct Handoff:
 flag sync.Atomic
 ack sync.Atomic
 payload uint[8]
 reply uint[4]

handoff_consumer(raw uint) uses mem sync panic:
 h = raw as *Handoff
 for r in 1..=2000:
  while h.flag.load() != r: _ = 0
  s uint = 0
  for i..8:
   want = r * 17 + i * 31
   assert(h.payload[i] == want)
   s += want
  for j..4:
   h.reply[j] = s + j * 13
  h.ack.store(r)

main() uses alloc io mem sync panic:
 // 1. 4-thread x 20k lock-free CAS increment storm + Once visibility
 ctr = sync.atomic(0)
 delta = sync.atomic(100000)
 on = sync.once()
 inits = sync.atomic(0)
 init_val uint = 0
 ca = CasArg{ctr=&ctr delta=&delta once=&on inits=&inits init_val=&init_val}
 trust:
  t0 = sync.spawn(cas_worker, (&ca) as uint) !_: trap()
  t1 = sync.spawn(cas_worker, (&ca) as uint) !_: trap()
  t2 = sync.spawn(cas_worker, (&ca) as uint) !_: trap()
  t3 = sync.spawn(cas_worker, (&ca) as uint) !_: trap()
  _ = t0.join(); _ = t1.join(); _ = t2.join(); _ = t3.join()
 assert(ctr.load() == 80000)
 assert(delta.load() == 100000)
 assert(inits.load() == 1 && init_val == 0x1234_5678)
 assert(ctr.xchg(99) == 80000 && ctr.load() == 99)

 // 2. Acquire/Release non-atomic payload handoff ping-pong (2000 rounds)
 h = Handoff{flag=sync.atomic(0) ack=sync.atomic(0)}
 tc = trust { sync.spawn(handoff_consumer, (&h) as uint) !_: trap() }
 for r in 1..=2000:
  s uint = 0
  for i..8:
   v = r * 17 + i * 31
   h.payload[i] = v
   s += v
  h.flag.store(r)
  while h.ack.load() != r: _ = 0
  for j..4:
   assert(h.reply[j] == s + j * 13)
 _ = tc.join()
 puts("OK")
""",
    ),
    TsanCase(
        name="spinlock_mutex_cond_wg",
        description="SpinLock contention + Mutex/Cond ring ping-pong + WaitGroup + LockGuard<T>",
        code="""import std/sync
import std/par

struct SpinShared:
 lock sync.SpinLock
 a uint
 b uint

spin_worker(raw uint) uses mem sync panic:
 s = raw as *SpinShared
 for _..5000:
  s.lock.lock()
  s.a += 1
  s.b += 3
  assert(s.b == s.a * 3)
  s.lock.unlock()

struct Ring:
 mu sync.Mutex
 not_empty sync.Cond
 not_full sync.Cond
 buf uint[4]
 head uint
 tail uint
 count uint
 prod_done uint
 sum uint

struct ProdArg:
 r *Ring
 base uint
 n uint

ring_prod(raw uint) uses mem sync panic:
 a = raw as *ProdArg
 r = a.r
 for i..a.n:
  r.mu.lock()
  while r.count == 4: r.not_full.wait(&r.mu)
  r.buf[r.tail] = a.base + i
  r.tail = (r.tail + 1) & 3
  r.count += 1
  r.not_empty.signal()
  r.mu.unlock()
 r.mu.lock()
 r.prod_done += 1
 r.not_empty.broadcast()
 r.mu.unlock()

ring_cons(raw uint) uses mem sync panic:
 r = raw as *Ring
 local_sum uint = 0
 while true:
  r.mu.lock()
  while r.count == 0 && r.prod_done < 2: r.not_empty.wait(&r.mu)
  if r.count == 0:
   r.mu.unlock()
   break
  v = r.buf[r.head]
  r.head = (r.head + 1) & 3
  r.count -= 1
  r.not_full.signal()
  r.mu.unlock()
  local_sum += v
 r.mu.lock()
 r.sum += local_sum
 r.mu.unlock()

struct GuardShared:
 mu *sync.Mutex
 total *uint

guard_worker(raw uint) uses mem sync:
 s = raw as *GuardShared
 mu = s.mu
 tot = s.total
 for _..500:
  _g = mu.guard()
  *tot += 1

struct WgTask:
 wg *sync.WaitGroup
 slot *uint
 val uint

wg_worker(raw uint) uses mem sync:
 t = raw as *WgTask
 *(t.slot) = t.val
 t.wg.done()

struct Pair:
 x uint
 y uint

lockguard_worker(raw uint) uses mem sync panic:
 lk = raw as *par.Locked<Pair>
 for _..1000:
  g = lk.lock()
  cur = g.get()
  assert(cur.y == cur.x * 2)
  g.set(Pair{x=cur.x + 1 y=cur.y + 2})

main() uses alloc io mem sync panic:
 // 1. SpinLock contention (4 threads x 5000)
 sp = SpinShared{lock=sync.spinlock() a=0 b=0}
 trust:
  s0 = sync.spawn(spin_worker, (&sp) as uint) !_: trap()
  s1 = sync.spawn(spin_worker, (&sp) as uint) !_: trap()
  s2 = sync.spawn(spin_worker, (&sp) as uint) !_: trap()
  s3 = sync.spawn(spin_worker, (&sp) as uint) !_: trap()
  _ = s0.join(); _ = s1.join(); _ = s2.join(); _ = s3.join()
 assert(sp.a == 20000 && sp.b == 60000)

 // 2. Mutex + Cond bounded ring ping-pong (2 prod x 1000, 2 cons, cap=4) + MutexGuard
 ring = Ring{mu=sync.mutex() not_empty=sync.cond() not_full=sync.cond()}
 p0 = ProdArg{r=&ring base=1 n=1000}
 p1 = ProdArg{r=&ring base=1001 n=1000}
 trust:
  c0 = sync.spawn(ring_cons, (&ring) as uint) !_: trap()
  c1 = sync.spawn(ring_cons, (&ring) as uint) !_: trap()
  pr0 = sync.spawn(ring_prod, (&p0) as uint) !_: trap()
  pr1 = sync.spawn(ring_prod, (&p1) as uint) !_: trap()
  _ = pr0.join(); _ = pr1.join(); _ = c0.join(); _ = c1.join()
 assert(ring.sum == 2001000 && ring.count == 0)

 gmu = sync.mutex()
 gtot uint = 0
 gs = GuardShared{mu=&gmu total=&gtot}
 trust:
  gm0 = sync.spawn(guard_worker, (&gs) as uint) !_: trap()
  gm1 = sync.spawn(guard_worker, (&gs) as uint) !_: trap()
  _ = gm0.join(); _ = gm1.join()
 assert(gtot == 1000)

 // 3. WaitGroup fan-out/fan-in (3 rounds x 4 workers)
 wg = sync.waitgroup()
 for rnd in 1..=3:
  slots uint[4]
  wg.add(4)
  t0 = WgTask{wg=&wg slot=&slots[0] val=rnd * 100 + 1}
  t1 = WgTask{wg=&wg slot=&slots[1] val=rnd * 100 + 2}
  t2 = WgTask{wg=&wg slot=&slots[2] val=rnd * 100 + 3}
  t3 = WgTask{wg=&wg slot=&slots[3] val=rnd * 100 + 4}
  trust:
   w0 = sync.spawn(wg_worker, (&t0) as uint) !_: trap()
   w1 = sync.spawn(wg_worker, (&t1) as uint) !_: trap()
   w2 = sync.spawn(wg_worker, (&t2) as uint) !_: trap()
   w3 = sync.spawn(wg_worker, (&t3) as uint) !_: trap()
   wg.wait()
   _ = w0.join(); _ = w1.join(); _ = w2.join(); _ = w3.join()
  assert(slots[0] == rnd * 100 + 1 && slots[1] == rnd * 100 + 2)
  assert(slots[2] == rnd * 100 + 3 && slots[3] == rnd * 100 + 4)

 // 4. Locked<T> + LockGuard<T> contention (4 threads x 1000)
 lk = par.locked<Pair>(Pair{x=0 y=0})
 trust:
  l0 = sync.spawn(lockguard_worker, (&lk) as uint) !_: trap()
  l1 = sync.spawn(lockguard_worker, (&lk) as uint) !_: trap()
  l2 = sync.spawn(lockguard_worker, (&lk) as uint) !_: trap()
  l3 = sync.spawn(lockguard_worker, (&lk) as uint) !_: trap()
  _ = l0.join(); _ = l1.join(); _ = l2.join(); _ = l3.join()
 fin = lk.get()
 assert(fin.x == 4000 && fin.y == 8000)
 prev = lk.swap(Pair{x=7 y=14})
 assert(prev.x == 4000 && lk.get().x == 7)
 puts("OK")
""",
    ),
]
