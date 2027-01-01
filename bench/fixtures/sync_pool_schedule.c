// Pause after the runtime unlock releases ownership and before it returns to Pool.
enum PoolActor { UNTRACKED, POOL_OWNER, POOL_EARLY, POOL_WAITER,
                 POOL_BEFORE, POOL_DURING, POOL_ACTORS };
enum PoolPoint { POOL_DRAINING=OWNER_UNLOCKED+1, POOL_WAITING, POOL_BEFORE_WAIT,
                 POOL_EARLY_UNLOCK, POOL_BOTH_PENDING, POOL_LATE_UNLOCK,
                 POOL_ONE_PENDING, POOL_DISPOSING, POOL_DURING_WAIT };
static _Thread_local enum PoolActor pool_actor;
static _Thread_local bool early_drained, seen_both;
static _Thread_local word observed_exits;
static pthread_t pool_threads[POOL_ACTORS];
static void (*pool_calls[POOL_ACTORS])(word);
static word pool_arg, pool_state, pool_mu, pool_cv, pool_life, pool_exits, pool_closing;
static _Atomic bool early_unlocked, late_unlocked, pool_freed;
static _Atomic word pool_slots;

word gate_slots_live(void) { return atomic_load(&pool_slots)!=0; }
void gate_watch_slots(word slots) {
 assert(slots && !gate_slots_live());
 atomic_store(&pool_slots,slots);
}

static word pool_load(word p) {
 word value=qq_at_ld(p);
 if (pool_actor==POOL_OWNER && p==pool_exits) {
  assert(early_drained && (qq_at_ld(pool_life)&CLOSED));
  if (value==0 && !seen_both) {
   seen_both=true;
   checkpoint(POOL_BOTH_PENDING,false);
  }
  if (value==1 && observed_exits==0) {
   assert(seen_both && atomic_load(&late_unlocked) && !atomic_load(&early_unlocked));
   checkpoint(POOL_ONE_PENDING,false);
  }
  observed_exits=value;
 }
 return value;
}

static void pool_unlock(word m) {
 qq_munlock(m);
 // A worker can unlock before the schedule publishes the pool handles.
 if (pool_actor==UNTRACKED || m!=pool_mu) return;
 if (pool_actor==POOL_OWNER) early_drained=true;
 else if (pool_actor==POOL_EARLY) {
  checkpoint(POOL_EARLY_UNLOCK,true);
  atomic_store(&early_unlocked,true);
 } else if (pool_actor==POOL_WAITER) {
  checkpoint(POOL_LATE_UNLOCK,true);
  atomic_store(&late_unlocked,true);
 }
}

static void pool_wait(word c, word m) {
 switch (pool_actor) {
 case POOL_OWNER:
  if (!early_drained) checkpoint(POOL_DRAINING,false);
  break;
 case POOL_WAITER: checkpoint(POOL_WAITING,false); break;
 case POOL_BEFORE: checkpoint(POOL_BEFORE_WAIT,false); break;
 case POOL_DURING: checkpoint(POOL_DURING_WAIT,false); break;
 default: break;
 }
 qq_cwait(c,m);
}

static void pool_assert_drained(void) {
 // The second unlock may return before disposal even if the closer skipped the final check.
 assert(observed_exits==2);
 assert(atomic_load(&early_unlocked) && atomic_load(&late_unlocked));
}

static void pool_mfree(word m) {
 if (pool_actor==POOL_OWNER && m==pool_mu) pool_assert_drained();
 qq_mfree(m);
}

static void pool_cfree(word c) {
 if (pool_actor==POOL_OWNER && c==pool_cv) pool_assert_drained();
 qq_cfree(c);
}

static void pool_free(void *p) {
 if (p && (word)(uintptr_t)p==atomic_load(&pool_slots)) atomic_store(&pool_slots,0);
 if (pool_actor!=POOL_OWNER || (word)(uintptr_t)p!=pool_state) {
  free(p);
  return;
 }
 pool_assert_drained();
 checkpoint(POOL_DISPOSING,true);
 free(p);
 atomic_store(&pool_freed,true);
}

static word pool_exchange(word p, word v) {
 if (pool_actor==POOL_OWNER && p==pool_closing) assert(atomic_load(&pool_freed));
 return qq_at_xchg(p,v);
}

static void *pool_step(void *p) {
 pool_actor=(enum PoolActor)(uintptr_t)p;
 pool_calls[pool_actor](pool_arg);
 if (pool_actor!=POOL_WAITER && pool_actor!=POOL_EARLY) assert(atomic_load(&pool_freed));
 return NULL;
}

static void pool_launch(enum PoolActor who, unsigned until) {
 assert(!pthread_create(&pool_threads[who],NULL,pool_step,(void *)(uintptr_t)who));
 await(until);
}

void gate_pool_scan(void (*close_call)(word), void (*wait_call)(word), void (*leave_call)(word),
                    word ctx, word state, word mu, word cv, word life, word exits, word closing) {
 pool_arg=ctx; pool_state=state; pool_mu=mu; pool_cv=cv; pool_life=life; pool_exits=exits; pool_closing=closing;
 pool_calls[POOL_OWNER]=pool_calls[POOL_BEFORE]=pool_calls[POOL_DURING]=close_call;
 pool_calls[POOL_EARLY]=leave_call;
 pool_calls[POOL_WAITER]=wait_call;
 pool_launch(POOL_OWNER,POOL_DRAINING);
 pool_launch(POOL_BEFORE,POOL_BEFORE_WAIT);
 pool_launch(POOL_WAITER,POOL_WAITING);
 pool_launch(POOL_EARLY,POOL_EARLY_UNLOCK);
 // The late waiter can leave while the last admitted caller is still returning from unlock.
 await(POOL_LATE_UNLOCK);
 await(POOL_BOTH_PENDING);
 release(POOL_LATE_UNLOCK);
 await(POOL_ONE_PENDING);
 release(POOL_EARLY_UNLOCK);
 await(POOL_DISPOSING);
 assert(!pthread_join(pool_threads[POOL_WAITER],NULL));
 pool_launch(POOL_DURING,POOL_DURING_WAIT);
 release(POOL_DISPOSING);
 for (enum PoolActor who=POOL_OWNER;who<POOL_ACTORS;who++) {
  if (who!=POOL_WAITER) assert(!pthread_join(pool_threads[who],NULL));
 }
 puts("pool drains both unlock tails, close followers wait for disposal");
}
