"""Handle and worker lifecycle fixtures for the ThreadSanitizer runner."""

if __package__:
    from .tsan_cases import TsanCase
else:
    from tsan_cases import TsanCase


LIFECYCLE_CASES = [
    TsanCase(
        name="net_loopback_mt",
        description="Multi-threaded std/net TcpListener + 4 concurrent clients loopback echo",
        code="""import std/net
import std/par
import std/sync

const N_CLIENTS = 4
const N_FRAMES = 8

handle_client(conn net.TcpStream) uses alloc io net sync panic:
 buf byte[16]
 resp byte[16]
 for _..N_FRAMES:
  assert(conn.poll_read(5000))
  conn.read_exact(buf[..]) !_: trap()
  for i..16:
   resp[i] = buf[i] ^ 0x20
  w = conn.write_str(resp[..] as str) !_: trap()
  assert(w == 16)

struct ClientArg:
 port uint
 cid uint
 ok_frames par.Shared<sync.Atomic>

client_worker(a ClientArg) uses alloc io net sync panic:
 c = if a.cid == 0:
  net.connect("127.0.0.1", a.port) !_: trap()
 elif a.cid == 1:
  net.connect_for_write("127.0.0.1", a.port) !_: trap()
 else:
  net.connect_timeout("127.0.0.1", a.port, 5000) !_: trap()
 req byte[16]
 rep byte[16]
 for f..N_FRAMES:
  for i..16:
   req[i] = ('a' as uint + ((a.cid * 7 + f * 3 + i) % 26)) as byte
  w = c.write_str(req[..] as str) !_: trap()
  assert(w == 16)
  ev = c.poll_events(net.POLL_IN, 5000) !_: trap()
  assert((ev & net.POLL_IN) != 0)
  c.read_exact(rep[..]) !_: trap()
  for i..16:
   assert(rep[i] == (req[i] ^ 0x20))
  _ = a.ok_frames.as_ref().inc()

main() uses alloc io net sync panic:
 ln = net.listen("127.0.0.1", 0) !_: trap()
 port = ln.port() !_: trap()
 assert(port > 0)
 ok_frames = par.shared(sync.atomic(0))
 // 4 concurrent client threads + 2 server worker threads = 6 worker threads total
 if true:
  srv_pool = sync.pool_new(2) !_: trap()
  clients = par.scope()
  for cid..N_CLIENTS:
   clients.go(client_worker, ClientArg{port=port cid=cid ok_frames=ok_frames.clone()}) !_: trap()
  pl = net.poller()
  pl.add(ln.fd, net.POLL_IN)
  for _..N_CLIENTS:
   ready = pl.wait(5000) !_: trap()
   assert(ready == 1 && (pl.revents(0) & net.POLL_IN) != 0)
   conn = ln.accept() !_: trap()
   assert(par.pool_submit(&srv_pool, handle_client, conn))
  clients.wait()
  srv_pool.wait()
 ln.close()
 assert(ok_frames.as_ref().load() == N_CLIENTS * N_FRAMES)
 puts("OK")
""",
    ),
    TsanCase(
        name="mutex_lifecycle_guard",
        description="C11 mutex cleanup and invalid raw lock calls stay TSan-clean",
        code=r"""
import std/par
import std/sync

_wrong_unlock(m sync.Mutex) uses alloc mem sync:
 m.unlock()

_wrong_free(m sync.Mutex) uses alloc sync:
 _ = m

main() uses alloc io mem sync panic:
 // 1. Unlocking an unlocked mutex and closing a locked mutex must stay TSan-clean.
 m1 = sync.mutex()
 m1.unlock()
 m1.lock()
 // 2. Unlocking a mutex from a non-owner thread must stay TSan-clean.
 m2 = sync.mutex()
 m2.lock()
 f1 = par.go_void(_wrong_unlock, m2) !_ { trap() }
 _ = f1.join()
 // 3. Moving a locked mutex to another thread and closing it there must stay TSan-clean.
 m3 = sync.mutex()
 m3.lock()
 f2 = par.go_void(_wrong_free, m3) !_ { trap() }
 _ = f2.join()
 // 4. Waiting on a condvar with an unlocked mutex must not trigger pthread UB.
 m4 = sync.mutex()
 cv = sync.cond()
 cv.wait(&m4)
 puts("OK")
""",
    ),
    TsanCase(
        name="issue41_waitgroup_close_during_work",
        description="WaitGroup.close waits for active work and blocked waiters before destroying sync state",
        code="""import std/sync
import std/time

struct WgCloseArg:
 wg *sync.WaitGroup
 finished *sync.Atomic

_wg_wait(raw uint) uses mem sync:
 a = raw as *WgCloseArg
 a.wg.wait()
 _ = a.finished.inc()

_wg_done(raw uint) uses mem sync:
 a = raw as *WgCloseArg
 time.sleep_ms(2)
 a.wg.done()

_wg_close(raw uint) uses mem alloc sync:
 a = raw as *WgCloseArg
 a.wg.close()
 _ = a.finished.inc()

main() uses alloc io mem sync panic:
 for _..20:
  wg = sync.waitgroup()
  wg.add(1)
  finished = sync.atomic(0)
  wa = WgCloseArg{wg=&wg finished=&finished}
  wt = sync.spawn(_wg_wait, (&wa) as uint) !_: trap()
  registered = false
  for _..1000:
   wg.mu.lock()
   registered = wg.waiters == 1
   wg.mu.unlock()
   if registered: break
   time.sleep_ms(1)
  assert(registered)
  ca = WgCloseArg{wg=&wg finished=&finished}
  ct = sync.spawn(_wg_close, (&ca) as uint) !_: trap()
  da = WgCloseArg{wg=&wg finished=&finished}
  dt = sync.spawn(_wg_done, (&da) as uint) !_: trap()
  _ = wt.join(); _ = dt.join(); _ = ct.join()
  assert(finished.load() == 2)
 puts("OK")
""",
    ),
    TsanCase(
        name="issue41_pool_close_late_waiters",
        description="Late Pool.wait callers stay blocked until close drains work",
        code="""import std/sync
import std/time
import std/vec

struct PoolCloseJob:
 gate, entered *sync.Atomic

struct PoolCloseArg:
 pool *sync.Pool
 entered, finished *sync.Atomic

pool_close_job(raw uint) uses mem sync:
 a = raw as *PoolCloseJob
 _ = a.entered.inc()
 while a.gate.load() == 0: _ = 0

pool_close_wait(raw uint) uses mem sync:
 a = raw as *PoolCloseArg
 _ = a.entered.inc()
 a.pool.wait()
 _ = a.finished.inc()

pool_close_pool(raw uint) uses alloc mem sync:
 a = raw as *PoolCloseArg
 _ = a.entered.inc()
 a.pool.close()
 _ = a.finished.inc()

main() uses alloc io mem sync panic:
 for _..5:
  pool = sync.pool_new(8) !_: trap()
  gate = sync.atomic(0)
  job_entered = sync.atomic(0)
  job = PoolCloseJob{gate=&gate entered=&job_entered}
  assert(trust { pool.submit(pool_close_job, (&job) as uint) })
  while job_entered.load() == 0: _ = 0
  entered = sync.atomic(0)
  finished = sync.atomic(0)
  arg = PoolCloseArg{pool=&pool entered=&entered finished=&finished}
  ct = sync.spawn(pool_close_pool, (&arg) as uint) !_: trap()
  closing = false
  for _..1000:
   closing = pool.is_closing()
   if closing: break
   time.sleep_ms(1)
  assert(closing)
  waits = vec.with_cap<sync.Thread>(8)
  for _..8: waits.push(sync.spawn(pool_close_wait, (&arg) as uint) !_: trap())
  registered = false
  for _..1000:
   registered = entered.load() >= 9
   if registered: break
   time.sleep_ms(1)
  assert(registered)
  early_finish = false
  for _..100:
   if finished.load() != 0:
    early_finish = true
    break
   time.sleep_ms(1)
  gate.store(1)
  for i..waits.len: _ = waits[i].join()
  waits.close()
  _ = ct.join()
  assert(!early_finish && finished.load() == 9)
 puts("OK")
""",
    ),
    TsanCase(
        name="issue41_chan_close_inflight_send",
        description="Chan.close waits for a sender that reserved a tail position before publishing its slot",
        code="""import std/sync

struct ClosePayload:
 bytes byte[65536]

struct ChanCloseArg:
 ch *sync.Chan<ClosePayload>
 ready, finished *sync.Atomic

chan_close_send(raw uint) uses mem sync:
 a = raw as *ChanCloseArg
 msg = ClosePayload{}
 msg.bytes[65535] = 1
 _ = a.ready.store(1)
 ok = a.ch.send(msg)
 _ = a.finished.store(if ok: 1 else: 2)

main() uses alloc io mem sync panic:
 for _..20:
  ch = sync.chan<ClosePayload>(1)
  ready = sync.atomic(0)
  finished = sync.atomic(0)
  arg = ChanCloseArg{ch=&ch ready=&ready finished=&finished}
  th = sync.spawn(chan_close_send, (&arg) as uint) !_: trap()
  while ready.load() == 0: _ = 0
  while (ch.tail.load() & 0x7fff_ffff_ffff_ffff) == 0: _ = 0
  ch.close()
  _ = th.join()
  assert(finished.load() == 1)
 puts("OK")
""",
    ),
    TsanCase(
        name="issue41_barrier_close_incomplete_round",
        description="Barrier.close releases and drains participants from an incomplete round",
        timeout_s=5.0,
        code="""import std/sync
import std/time

struct BarrierCloseArg:
 bar *sync.Barrier
 entered, finished *sync.Atomic

barrier_close_wait(raw uint) uses mem sync:
 a = raw as *BarrierCloseArg
 _ = a.entered.inc()
 a.bar.wait()
 _ = a.finished.inc()

main() uses alloc io mem sync panic:
 for _..20:
  bar = sync.barrier(3)
  entered = sync.atomic(0)
  finished = sync.atomic(0)
  arg = BarrierCloseArg{bar=&bar entered=&entered finished=&finished}
  wt0 = sync.spawn(barrier_close_wait, (&arg) as uint) !_: trap()
  wt1 = sync.spawn(barrier_close_wait, (&arg) as uint) !_: trap()
  ready = false
  for _..1000:
   bar.mu.lock()
   ready = bar.waiters == 2
   bar.mu.unlock()
   if ready: break
   time.sleep_ms(1)
  assert(ready && entered.load() == 2)
  bar.close()
  _ = wt0.join(); _ = wt1.join()
  assert(finished.load() == 2)
 puts("OK")
""",
    ),
    TsanCase(
        name="hash_seed_concurrent_init",
        description="Barrier-synchronized first-use hash seed calls and counter mixing",
        code="""import std/sync

struct SeedBatch:
 start *sync.Barrier
 seeds uint[64]

seed_worker(raw uint) uses mem sync panic:
 batch = raw as *SeedBatch
 batch.start.wait()
 for i..64:
  batch.seeds[i] = sys_hash_seed()

main() uses alloc io mem sync panic:
 start = sync.barrier(4)
 a = SeedBatch{start=&start}
 b = SeedBatch{start=&start}
 c = SeedBatch{start=&start}
 d = SeedBatch{start=&start}
 trust:
  ta = sync.spawn(seed_worker, (&a) as uint) !_: trap()
  tb = sync.spawn(seed_worker, (&b) as uint) !_: trap()
  tc = sync.spawn(seed_worker, (&c) as uint) !_: trap()
  td = sync.spawn(seed_worker, (&d) as uint) !_: trap()
  _ = ta.join(); _ = tb.join(); _ = tc.join(); _ = td.join()
 start.close()
 for i..64:
  assert(a.seeds[i] != 0 && b.seeds[i] != 0 && c.seeds[i] != 0 && d.seeds[i] != 0)
 puts("OK")
""",
    ),

]
