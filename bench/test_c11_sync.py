#!/usr/bin/env python3
"""Exercise both emitted C runtimes with a held mutex, a condition waiter and ordinary atomic words."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """
import std/par
extern reject_starts(on uint) uint uses mem
extern watch_release(m uint) uint uses mem
extern lock_checkpoint(step uint) uint uses mem
extern check_atomic_gate() int uses sync
struct Job: mu,cv,phase,n uint

_queued(m uint) uses sync mem:
 _=lock_checkpoint(1)
 mutex_lock(m)
 mutex_unlock(m)

_worker(p uint) uses sync mem:
 j=p as *Job
 mutex_lock(j.mu)
 atomic_store(&j.phase,1)
 while atomic_load(&j.phase)==1: _=0
 while atomic_load(&j.phase)==2: cond_wait(j.cv,j.mu)
 _=atomic_add(&j.n,2)
 mutex_unlock(j.mu)

// A failed start must drop the clone before the caller handles the error.
_rejected_start(no_result bool) bool uses sync alloc panic:
 s=par.shared(7)
 if no_result:
  _=par.go_void(|v par.Shared<uint>|trap(),s.clone()) !thread: return s.strong_count()==1
 else:
  _=par.go(|v par.Shared<uint>|{trap();v},s.clone()) !thread: return s.strong_count()==1
 false

main() int uses sync mem alloc panic:
 _=reject_starts(1)
 if !_rejected_start(false)||reject_starts(1)!=1: return 12
 if !_rejected_start(true)||reject_starts(0)!=2: return 13
 j=Job{mu=mutex_new() cv=cond_new()}
 _=watch_release(j.mu)
 // Pause a locker at the native lock call, after enrollment but before acquisition.
 mutex_lock(j.mu)
 pending=thread_spawn(_queued,j.mu)
 if pending==0: return 14
 _=lock_checkpoint(2)
 mutex_free(j.mu)
 _=lock_checkpoint(3)
 if thread_join(pending)!=0: return 15
 h=thread_spawn(_worker,(&j) as uint)
 if h==0: return 1
 while atomic_load(&j.phase)==0: _=0
 mutex_free(j.mu)
 atomic_store(&j.phase,2)
 // Acquisition proves the worker entered cond_wait. It still needs the mutex.
 mutex_lock(j.mu)
 mutex_free(j.mu)
 mutex_free(j.mu)
 mutex_lock(j.mu)
 atomic_store(&j.phase,3)
 cond_signal(j.cv)
 mutex_unlock(j.mu)
 if thread_join(h)!=0: return 2
 if atomic_cas(&j.n,2,41)!=2 || atomic_cas(&j.n,2,5)!=41: return 3
 if atomic_sub(&j.n,4)!=41 || atomic_xchg(&j.n,7)!=37 || atomic_load(&j.n)!=7: return 4
 cond_free(j.cv)
 _=watch_release(0)
 mutex_free(j.mu)
 if watch_release(0)!=1: return 5
 check_atomic_gate()
"""

# Stop at an early release, before another thread could reuse the handle.
OBSERVER = """
static uintptr_t watched;
static unsigned allow, released;
uint64_t watch_release(uint64_t m){
    if(m) watched=(uintptr_t)m;
    else allow=1;
    return released;
}
static void checked_free(void *p){
    if((uintptr_t)p==watched){
        if(!allow || ++released!=1) _Exit(81);
    }
    free(p);
}
#define free checked_free

static _Thread_local int pause_locker;
static int lock_step;
uint64_t lock_checkpoint(uint64_t step){
    if(step==1){pause_locker=1;return 0;}
    if(pthread_mutex_lock(&observed_mu))abort();
    if(step==3){
        lock_step=2;
        if(pthread_cond_signal(&observed_cv))abort();
    }else{
        while(!lock_step)if(pthread_cond_wait(&observed_cv,&observed_mu))abort();
    }
    if(pthread_mutex_unlock(&observed_mu))abort();
    return 0;
}
static int checked_lock(pthread_mutex_t *mu){
    if(pause_locker){
        pause_locker=0;
        if(pthread_mutex_lock(&observed_mu))abort();
        lock_step=1;
        if(pthread_cond_signal(&observed_cv))abort();
        while(lock_step==1)if(pthread_cond_wait(&observed_cv,&observed_mu))abort();
        if(pthread_mutex_unlock(&observed_mu))abort();
    }
    return pthread_mutex_lock(mu);
}
#undef pthread_mutex_lock
#define pthread_mutex_lock checked_lock
"""


# Observe enrollment in the gate's wait path before letting the owner release.
GATE_OBSERVER = """
static pthread_mutex_t observed_mu=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t observed_cv=PTHREAD_COND_INITIALIZER;
static _Thread_local int observe_wait;
static unsigned observed;

static void mark_wait(void){
    if(!observe_wait)return;
    observe_wait=0;
    if(pthread_mutex_lock(&observed_mu))abort();
    ++observed;
    if(pthread_cond_signal(&observed_cv)||pthread_mutex_unlock(&observed_mu))abort();
}

#ifdef _WIN32
#include <windows.h>
static BOOL wait_observed(PCONDITION_VARIABLE cv, PSRWLOCK mu, DWORD ms, ULONG flags){
    mark_wait();
    return SleepConditionVariableSRW(cv,mu,ms,flags);
}
#undef SleepConditionVariableSRW
#define SleepConditionVariableSRW wait_observed
#else
static int wait_observed(pthread_cond_t *cv, pthread_mutex_t *mu){
    mark_wait();
    return pthread_cond_wait(cv,mu);
}
#define pthread_cond_wait wait_observed
#endif
"""

GATE_CHECKS = """
#ifdef _WIN32
#undef SleepConditionVariableSRW
#else
#undef pthread_cond_wait
#endif
static void *gate_worker(void *word){
    observe_wait=1;
    uint64_t old=qq_at_add((uint64_t)(uintptr_t)word,1);
    return (void*)(uintptr_t)(old!=19 && old!=20);
}

int64_t check_atomic_gate(void){
    _Alignas(64) uint8_t wire[128]={0};
    uint64_t p=(uint64_t)(uintptr_t)(wire+61);
    qq_at_st(p,11);
    if(qq_at_add(p,4)!=11 || qq_at_sub(p,1)!=15) return 6;
    if(qq_cas(p,0,2)!=14 || qq_cas(p,14,3)!=14) return 7;
    if(qq_at_xchg(p,19)!=3 || qq_at_ld(p)!=19) return 8;
    _Alignas(8) uint64_t aligned=1;
    if(qq_at_add((uint64_t)(uintptr_t)&aligned,4)!=1 || aligned!=5) return 9;

    pthread_t workers[2];
    qq_at_enter();
    for(unsigned i=0;i<2;++i){
        if(pthread_create(&workers[i],NULL,gate_worker,wire+61))abort();
    }
    if(pthread_mutex_lock(&observed_mu))abort();
    while(observed<2){
        if(pthread_cond_wait(&observed_cv,&observed_mu))abort();
    }
    if(pthread_mutex_unlock(&observed_mu))abort();
    qq_at_leave();
    for(unsigned i=0;i<2;++i){
        void *err;
        if(pthread_join(workers[i],&err)||err)return 10;
    }
    return qq_at_ld(p)==21 ? 0 : 11;
}
"""


REJECTED_START = """
#include <errno.h>
static uint64_t rejecting, refused;
uint64_t reject_starts(uint64_t on){
    rejecting=on;
    return refused;
}
static int observed_create(pthread_t *t, const pthread_attr_t *attr, void *(*fn)(void *), void *arg){
    if(!rejecting)return pthread_create(t,attr,fn,arg);
    ++refused;
    return EAGAIN;
}
#undef pthread_create
#define pthread_create observed_create
"""


def check(cc, compiler, tmp):
    src, out, exe = tmp / "sync.qq", tmp / "sync.c", tmp / "sync"
    src.write_text(PROGRAM)
    subprocess.run([compiler, "build", "-t", "c11", "--release", "-o", out, src],
                   env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
    code = out.read_text()
    helpers = code.index("static inline uint64_t qq_at_ld(")
    branch = code.rindex("#if", 0, helpers)
    line_end = code.index("\n", branch)
    header = "#include <stdatomic.h>\n"
    gate = code.rindex(header, 0, branch) + len(header)
    undef = "#undef QQ_AT_FAST\n"
    gate_end = code.index(undef, helpers) + len(undef)
    for label, condition in (("native", code[branch:line_end]), ("portable", "#if 0")):
        out.write_text(code[:gate] + GATE_OBSERVER + code[gate:branch] + OBSERVER +
                       condition + code[line_end:gate_end] + GATE_CHECKS + REJECTED_START + code[gate_end:])
        subprocess.run([cc, "-std=c11", "-O2", "-pthread", "-Werror=address-of-packed-member",
                        out, "-lm", "-o", exe], check=True, timeout=30)
        subprocess.run([exe], check=True, timeout=10)
        print("PASS", compiler, label, "queued lock, owner, condition, atomic gate and rejected starts")


def affinity(cc, compiler, tmp):
    if not sys.platform.startswith("linux") or not hasattr(os, "sched_getaffinity"):
        return
    src, out, exe = tmp / "cpus.qq", tmp / "cpus.c", tmp / "cpus"
    src.write_text("main() uses io: print_u(cpu_count())\n")
    subprocess.run([compiler, "build", "-t", "c11", "--release", "-o", out, src],
                   env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
    subprocess.run([cc, "-std=c11", "-O2", out, "-o", exe], check=True, timeout=30)
    allowed = os.sched_getaffinity(0)
    try:
        for mask in ({max(allowed)}, {min(allowed), max(allowed)}):
            os.sched_setaffinity(0, mask)
            got = int(subprocess.check_output([exe], timeout=10))
            assert got == len(mask), (compiler, mask, got)
    finally:
        os.sched_setaffinity(0, allowed)
    print("PASS", compiler, "cpu_count follows Linux thread affinity")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    p.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    p.add_argument("--cc", default="clang")
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        for compiler in (args.qq, args.qqc):
            check(args.cc, compiler.resolve(), Path(tmp))
            affinity(args.cc, compiler.resolve(), Path(tmp))


if __name__ == "__main__":
    main()
