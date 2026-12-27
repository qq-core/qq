#!/usr/bin/env python3
"""Explore a bounded set of gate interleavings in C11 from both compilers."""
import argparse
from pathlib import Path
import re
import shutil
import tempfile

from seed_fixture import ROOT, seed_copy
from torture_output import compiler_env, run_cmd, std_path

# The closer seals the gate. One worker may leave without taking the
# lock. The other worker always leaves under the lock. Neither worker
# can rely on a spurious wake, but the closer can receive one.
# The second scan keeps the first worker and races two real close calls.
DRIVER = """
extern gate_scan(run fn(uint),ctx,ops,closing,mh,ch,mu,cv uint) uses mem
extern gate_actor() uint uses mem
extern gate_live() uses mem
extern gate_done() uses mem
_gate_actor(a uint) uses mem sync alloc:
 g=a as *Barrier
 who=gate_actor()
 if who==3: g.close()
 elif who==0:
  raw.seal(&g.ops._v)
  g.mu.lock()
  _drain(&g.ops,&g.mu,&g.cv)
  g.mu.unlock()
  gate_done()
 elif raw.enter(&g.ops._v):
  gate_live()
  if who==1: _gate_leave(&g.ops,&g.mu,&g.cv)
  else:
   g.mu.lock()
   _gate_leave_locked(&g.ops,&g.cv)
   g.mu.unlock()

// The two-worker scan never fills the counter. Check the last admissible
// count before sealing and verify that sealing preserves every low bit.
_gate_counter_limits() uses sync panic:
 closed uint=1<<63
 starts uint[6]=[0,closed-2,closed-1,closed,closed+1,~0]
 for i..starts.len:
  g=raw.word_new(starts[i])
  allow=i<2
  assert(raw.enter(&g)==allow)
  live=starts[i]+(allow as uint)
  assert(raw.word_load(&g)==live)
  raw.seal(&g)
  assert(raw.word_load(&g)==(live|closed))
  raw.seal(&g)
  assert(!raw.enter(&g)&&raw.word_load(&g)==(live|closed))

gate_driver() uses mem alloc sync panic:
 _gate_counter_limits()
 b=barrier(2)
 gate_scan(_gate_actor,&b as uint,&b.ops as uint,&b.closing as uint,&b.mu.h as uint,&b.cv.h as uint,b.mu.h,b.cv.h)
"""

# Replace only the runtime operations during the scan. The checks use
# sequentially consistent atomics and a mutex with atomic park and unlock.
# Each recorded reply is a count in 0..2 plus the high bit.
MODEL = r"""#ifdef NDEBUG
#error "Gate checks require assertions"
#endif
#include <assert.h>
#include <setjmp.h>
#include <stdio.h>

// Each actor runs the emitted function again from entry. Returning its
// recorded results reconstructs the local state at its next operation.
// The function under test writes shared state only through the hooks.
typedef uint64_t word;
enum { LOAD, CAS, SUB, LOCK, UNLOCK, PARK, SIGNAL, USE, DRAINED, RETURN,
       CLAIM, POLL, CHECK, XCHG, TAKE_CV, FREE_CV, TAKE_MU, FREE_MU, PUBLISH };
static const unsigned teardown[]={TAKE_CV, FREE_CV, TAKE_MU, FREE_MU, PUBLISH};
enum { ACTORS=3, LIMIT=24, ROWS=1<<18, CLOSERS=(1<<0)|(1<<2),
       PUBLISHED=sizeof teardown/sizeof *teardown };
#define CLOSED (UINT64_C(1)<<63)
typedef struct {
 word count;
 unsigned char reply[ACTORS][LIMIT];
 unsigned n[ACTORS], holder, parked, finished, live, used, drained, spurious;
 unsigned attempts, owner, phase, polled;
} State;
_Static_assert(sizeof(State)==sizeof(word)+ACTORS*LIMIT+14*sizeof(unsigned), "unpacked state");
static State *at, seen[ROWS];
static unsigned char occupied[ROWS];
static jmp_buf boundary;
static void (*step)(word);
static word arg, address, closing, mh, ch, mutex, cond, expected, value;
static unsigned competing, winners, polls, late;
static unsigned active, actor, pos, op, states, edges, races, waits, wakes, spurious, ends;

static word event(unsigned kind, word a, word b) {
 if (pos<at->n[actor]) {
  unsigned saved=at->reply[actor][pos++];
  return (saved&3)|(saved&4 ? CLOSED : 0);
 }
 assert(pos<LIMIT);
 op=kind; expected=a; value=b;
 longjmp(boundary,1);
}
static word atomic_event(unsigned kind, word p, word a, word b) {
 if (p==address) {
  assert(kind==LOAD || kind==CAS || kind==SUB);
  return event(kind,a,b);
 }
 assert(competing);
 if (p==closing) {
  assert(kind==LOAD || kind==CAS || kind==PUBLISH);
  return event(kind==LOAD ? POLL : kind==CAS ? CLAIM : PUBLISH,a,b);
 }
 // Replay exchanges without changing the real handles. Each exchange
 // must take a live handle exactly once, so its reply is predetermined.
 assert((kind==LOAD && p==mh) || (kind==XCHG && (p==mh || p==ch)));
 event(kind==LOAD ? CHECK : p==mh ? TAKE_MU : TAKE_CV,0,b);
 return p==mh ? mutex : cond;
}
static int closer(unsigned i) { return competing ? (CLOSERS & (1u<<i)) : i==0; }
word gate_actor(void) { return competing && closer(actor) ? 3 : actor; }
void gate_live(void) { event(USE,0,0); }
void gate_done(void) { event(DRAINED,0,0); }

static void request(State *s, unsigned i) {
 at=s; actor=i; pos=0;
 if (!setjmp(boundary)) {
  step(arg);
  assert(pos==s->n[i]);
  op=RETURN;
 }
}

// No hash collision pruning. Equal histories and shared state imply
// identical choices because a replay depends only on the recorded words.
static int visit(State *s) {
 unsigned h=0;
 const unsigned char *p=(const unsigned char *)s;
 for (size_t i=0;i<sizeof(*s);i++) h=h*31+p[i];
 for (unsigned i=h%ROWS;;i=(i+1)%ROWS) {
  if (!occupied[i]) {
   states++;
   assert(states<ROWS);
   occupied[i]=1; seen[i]=*s;
   return 1;
  }
  if (!memcmp(&seen[i],s,sizeof(*s))) return 0;
 }
}

static void explore(State *s) {
 if (!visit(s)) return;
 assert((s->count&~CLOSED)==(!!(s->live&2)+!!(s->live&4)));
 if (s->finished==(1u<<ACTORS)-1) {
  assert(s->drained && s->count==CLOSED && !s->holder && !s->parked);
  if (competing) {
   assert(s->phase==PUBLISHED && s->attempts==CLOSERS);
   winners|=s->owner;
  }
  ends++;
  return;
 }
 int moved=0;
 for (unsigned i=0;i<ACTORS;i++) {
  unsigned bit=1u<<i;
  if ((s->finished|s->parked)&bit) continue;
  request(s,i);
  State t=*s;
  word result=0;
  switch (op) {
  case CLAIM:
   assert(closer(i) && expected==0 && value==1 && !(s->attempts&bit));
   t.attempts|=bit;
   if (!s->owner) t.owner=bit;
   else {
    result=s->phase==PUBLISHED ? 2 : 1;
    if (result==2) late++;
   }
   break;
  case POLL:
   assert((s->attempts&bit) && s->owner!=bit);
   if (s->phase==PUBLISHED) result=2;
   else {
    // One failed poll exercises the loop. Repeating it before
    // publication cannot change the state or enable another actor.
    if (s->polled) continue;
    t.polled=1; polls++; result=1;
   }
   break;
  case CHECK:
   assert(s->owner==bit && !s->phase);
   break;
  case TAKE_CV: case FREE_CV: case TAKE_MU: case FREE_MU: case PUBLISH:
   assert(s->owner==bit && s->count==CLOSED && !s->holder && !s->parked);
   assert(s->phase<PUBLISHED && teardown[s->phase]==op);
   assert(value==(op==PUBLISH ? 2 : 0));
   t.phase++; t.drained=1;
   break;
  case LOAD: result=s->count; break;
  case CAS:
   result=s->count;
   if (expected!=result) { races++; break; }
   if (closer(i)) {
    assert(!competing || s->owner==bit);
    assert(value==(result|CLOSED));
   } else if (value>result) {
    assert(!(result&CLOSED) && !(s->live&bit) && value==result+1);
    t.live|=bit;
   } else {
    assert(!(result&CLOSED) && (s->live&s->used&bit) && value==result-1);
    t.live&=~bit;
   }
   t.count=value;
   break;
  case SUB:
   assert((s->live&s->used&bit) && s->holder==bit && value==1);
   t.live&=~bit; result=t.count--;
   break;
  case LOCK:
   if (s->holder) continue;
   assert(!s->drained);
   if (competing && closer(i)) assert(s->owner==bit);
   t.holder=bit;
   break;
  case UNLOCK:
   assert(s->holder==bit);
   t.holder=0;
   break;
  case PARK:
   assert(closer(i) && s->holder==bit && s->count>CLOSED);
   t.holder=0; t.parked=bit; waits++;
   break;
  case SIGNAL:
   assert(s->holder==bit);
   if (t.parked) wakes++;
   t.parked=0;
   break;
  case USE:
   assert(!s->drained && (s->live&bit) && !(s->used&bit));
   t.used|=bit;
   break;
  case DRAINED:
   assert(!i && !s->drained && s->count==CLOSED && !s->holder);
   t.drained=1;
   break;
  case RETURN:
   assert(!(s->live&bit) && s->holder!=bit);
   if (competing && closer(i)) assert(s->phase==PUBLISHED);
   if (!closer(i) && !(s->used&bit)) assert(s->count&CLOSED);
   t.finished|=bit;
   break;
  }
  if (op!=RETURN) {
   assert((result&~CLOSED)<=2);
   t.reply[i][t.n[i]++]=(result&3)|(result&CLOSED ? 4 : 0);
  }
  moved=1; edges++;
  explore(&t);
 }
 assert(moved);
 // A spurious wake must never be necessary for progress.
 if (s->parked && !s->spurious) {
  State t=*s;
  t.parked=0; t.spurious=1; spurious++;
  edges++;
  explore(&t);
 }
}
static void scan(void) {
 memset(occupied,0,sizeof occupied);
 states=edges=ends=races=waits=wakes=spurious=0;
 State start={0};
 explore(&start);
 assert(ends && waits && wakes && spurious && races);
 printf("%u states, %u steps, %u terminal states, %u failed CAS, %u waits, %u signals, %u spurious wakes\n",
        states,edges,ends,races,waits,wakes,spurious);
}

void gate_scan(void (*f)(word),word ctx,word ops,word flag,word ma,word ca,word m,word c) {
 address=ops; closing=flag; mh=ma; ch=ca; mutex=m; cond=c;
 step=f; arg=ctx; active=1;
 scan();
 competing=1;
 scan();
 active=0;
 assert(winners==CLOSERS && polls && late);
 printf("%u waiting polls, %u late claims\n",polls,late);
}

#define qq_at_st(p,v) (active ? (void)atomic_event(PUBLISH,p,0,v) : qq_at_st(p,v))
#define qq_at_xchg(p,v) (active ? atomic_event(XCHG,p,0,v) : qq_at_xchg(p,v))
#define qq_cfree(c) (active ? (void)(assert((c)==cond),event(FREE_CV,0,0)) : qq_cfree(c))
#define qq_mfree(m) (active ? (void)(assert((m)==mutex),event(FREE_MU,0,0)) : qq_mfree(m))
#define qq_at_add(p,v) (assert(!active),qq_at_add(p,v))
#define qq_at_ld(p) (active ? atomic_event(LOAD,p,0,0) : qq_at_ld(p))
#define qq_cas(p,a,b) (active ? atomic_event(CAS,p,a,b) : qq_cas(p,a,b))
#define qq_at_sub(p,v) (active ? atomic_event(SUB,p,0,v) : qq_at_sub(p,v))
#define qq_mlock(m) (active ? (void)(assert((m)==mutex),event(LOCK,0,0)) : qq_mlock(m))
#define qq_munlock(m) (active ? (void)(assert((m)==mutex),event(UNLOCK,0,0)) : qq_munlock(m))
#define qq_cwait(c,m) (active ? (void)(assert((c)==cond && (m)==mutex),event(PARK,0,0),event(LOCK,0,0)) : qq_cwait(c,m))
#define qq_cbcast(c) (active ? (void)(assert((c)==cond),event(SIGNAL,0,0)) : qq_cbcast(c))
"""


def check(folder, compiler, cc):
    env = dict(compiler_env(), QQ_STD=str(folder / "std"))

    def run(*cmd):
        rc, out, err, timeout = run_cmd(list(map(str, cmd)), 45, folder, env)
        if rc or timeout or err:
            raise RuntimeError(f"{cmd[0]} exit={rc} timeout={timeout}\n{out[-1000:]}{err[-2000:]}")
        return out

    source = folder / (compiler.name + ".c")
    run(compiler, "build", "--release", "-t", "c11", "-o", source, "main.qq")
    text = source.read_text(encoding="utf-8")
    decl = re.findall(r'^extern .*QQ_SYM\("gate_scan"\);$', text, re.M)
    if len(decl) != 1:
        raise ValueError("expected one gate driver declaration")
    program = text.replace(decl[0], MODEL + "\n" + decl[0])
    source.write_text(program, encoding="utf-8")
    exe = folder / "replay"
    run(cc, "-O2", "-std=c11", "-pthread", source, "-lm", "-o", exe)
    result = run(exe).strip()
    row = r"\d+ states, \d+ steps, \d+ terminal states, \d+ failed CAS, \d+ waits, \d+ signals, \d+ spurious wakes\n"
    if not re.fullmatch(row + row + r"\d+ waiting polls, \d+ late claims", result):
        raise ValueError(f"missing gate coverage for {compiler}")
    gate, close, coverage = result.splitlines()
    print(f"PASS {compiler.name} gate {gate}")
    print(f"PASS {compiler.name} competing close {close}, {coverage}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_gate_") as work:
        folder = Path(work)
        std = folder / "std"
        shutil.copytree(std_path(), std)
        sync = std / "sync.qq"
        # Run the driver in the same package without exposing any private helpers.
        code = sync.read_text(encoding="utf-8")
        code = re.sub(r"^///.*\n", "", code, flags=re.M)
        sync.write_text(code + DRIVER, encoding="utf-8")
        (folder / "main.qq").write_text("import std/sync\nmain() uses mem alloc sync panic: sync.gate_driver()\n", encoding="utf-8")
        first = check(folder, seed_copy(folder, args.qqc.resolve()), args.cc)
        second = check(folder, args.qq.resolve(), args.cc)
        if first != second:
            raise ValueError("different gate coverage across compilers")


if __name__ == "__main__":
    main()
