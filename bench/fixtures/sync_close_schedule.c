// Run real close calls with their stack frames intact. The checkpoints run
// around the emitted synchronization operations and do not replace them.
enum CloseActor { WORKER, OWNER, EARLY, RETRY, PARKED, IN_FLIGHT, LATE, CLOSE_ACTORS };
enum ClosePoint {
 ADMITTED, DRAIN_WAIT, LINKED, RETRY_CAS, PARKED_WAIT, RETRY_WAIT, FINAL_CAS, PUBLISHED, OWNER_UNLOCKED
};
enum { TAKE_COND, FREE_COND, TAKE_MUTEX, FREE_MUTEX, PUBLISH, COMPLETE };

static pthread_mutex_t schedule_mu=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t schedule_cv=PTHREAD_COND_INITIALIZER;
static unsigned arrived, released, close_phase;
static bool close_running;
static _Thread_local enum CloseActor close_actor;
static pthread_t threads[CLOSE_ACTORS];

typedef struct {
 word mu, cv, link;
 unsigned tries, waits, signals, freed;
} Follower;
static Follower followers[CLOSE_ACTORS];

static void checkpoint(unsigned point, bool pause) {
 unsigned bit=1u<<point;
 assert(!pthread_mutex_lock(&schedule_mu));
 arrived|=bit;
 assert(!pthread_cond_broadcast(&schedule_cv));
 while (pause && !(released&bit)) assert(!pthread_cond_wait(&schedule_cv,&schedule_mu));
 assert(!pthread_mutex_unlock(&schedule_mu));
}

static void await(unsigned point) {
 assert(!pthread_mutex_lock(&schedule_mu));
 while (!(arrived&(1u<<point))) assert(!pthread_cond_wait(&schedule_cv,&schedule_mu));
 assert(!pthread_mutex_unlock(&schedule_mu));
}

static void release(unsigned point) {
 assert(!pthread_mutex_lock(&schedule_mu));
 released|=1u<<point;
 assert(!pthread_cond_broadcast(&schedule_cv));
 assert(!pthread_mutex_unlock(&schedule_mu));
}

static void advance(unsigned phase) {
 assert(close_actor==OWNER && close_phase==phase && qq_at_ld(address)==CLOSED);
 if (phase==TAKE_COND) assert(!qq_mu_ld((qq_mu *)(uintptr_t)mutex));
 close_phase++;
}

static word close_cas(word p, word expected, word desired) {
 if (p!=closing) return qq_cas(p,expected,desired);
 if (!expected) {
  assert(desired==1);
  word old=qq_cas(p,expected,desired);
  if (close_actor==OWNER) assert(old==0);
  else if (close_actor==LATE) assert(old==2);
  else assert(old!=0 && old!=2);
  return old;
 }
 assert(close_actor>=EARLY && close_actor<=IN_FLIGHT && desired>2);
 Follower *f=&followers[close_actor];
 if (f->tries++==0) {
  if (close_actor==RETRY) checkpoint(RETRY_CAS,true);
  if (close_actor==IN_FLIGHT) checkpoint(FINAL_CAS,true);
 }
 word old=qq_cas(p,expected,desired);
 if (old==expected) {
  assert(!f->link);
  f->link=desired;
  if (close_actor==EARLY) checkpoint(LINKED,true);
 } else if (close_actor==RETRY) {
  assert(f->tries==1 && old>2);
 } else {
  assert(close_actor==IN_FLIGHT && old==2);
 }
 return old;
}

static word close_xchg(word p, word v) {
 if (p==closing) {
  advance(PUBLISH);
  assert(v==2);
  word old=qq_at_xchg(p,v);
  assert(old==followers[RETRY].link && old>2);
  checkpoint(PUBLISHED,true);
  return old;
 }
 if (p==ch || p==mh) {
  advance(p==ch ? TAKE_COND : TAKE_MUTEX);
  assert(v==0);
  word old=qq_at_xchg(p,v);
  assert(old==(p==ch ? cond : mutex));
  return old;
 }
 return qq_at_xchg(p,v);
}

static word close_new(bool is_mutex) {
 assert(close_actor>=EARLY && close_actor<=IN_FLIGHT);
 Follower *f=&followers[close_actor];
 word *handle=is_mutex ? &f->mu : &f->cv;
 assert(!*handle);
 return *handle=is_mutex ? qq_mnew() : qq_cnew();
}

static void close_free(word h, bool is_mutex) {
 if (h==(is_mutex ? mutex : cond)) advance(is_mutex ? FREE_MUTEX : FREE_COND);
 else {
  enum CloseActor i=close_actor;
  if (i==OWNER) {
   for (i=EARLY;i<=PARKED;i++) {
    Follower *f=&followers[i];
    if (h==(is_mutex ? f->mu : f->cv)) break;
   }
   assert(i<=PARKED && followers[i].signals==1);
  }
  assert(i>=EARLY && i<=IN_FLIGHT);
  Follower *f=&followers[i];
  unsigned bit=is_mutex ? 1 : 2;
  assert(h==(is_mutex ? f->mu : f->cv) && !(f->freed&bit));
  f->freed|=bit;
 }
 if (is_mutex) qq_mfree(h);
 else qq_cfree(h);
}

static void close_wait(word c, word m) {
 if (c==cond) {
  assert(close_actor==OWNER && m==mutex && qq_at_ld(address)>CLOSED);
  checkpoint(DRAIN_WAIT,false);
 } else {
  assert(close_actor==RETRY || close_actor==PARKED);
  Follower *f=&followers[close_actor];
  assert(c==f->cv && m==f->mu && f->link);
  unsigned waits=f->waits++;
  // Reacquiring immediately is a spurious wake with the mutex still held.
  if (close_actor==PARKED && waits==0) return;
  checkpoint(close_actor==RETRY ? RETRY_WAIT : PARKED_WAIT,false);
 }
 qq_cwait(c,m);
}

static void close_signal(word c) {
 assert(close_actor==OWNER && close_phase==COMPLETE);
 for (enum CloseActor i=EARLY;i<=PARKED;i++) {
  Follower *f=&followers[i];
  if (f->cv!=c) continue;
  assert(f->link && !f->signals++);
  assert(qq_mu_ld((qq_mu *)(uintptr_t)f->mu)==qq_tid());
  qq_csig(c);
  return;
 }
 assert(!"signal must address a registered follower");
}

static void close_unlock(word m) {
 qq_munlock(m);
 // The follower may return while the notifier is still inside unlock.
 if (close_actor==OWNER && m==followers[RETRY].mu) checkpoint(OWNER_UNLOCKED,true);
}

static void *close_step(void *p) {
 close_actor=(enum CloseActor)(uintptr_t)p;
 step(arg);
 return NULL;
}
static void launch(enum CloseActor i, enum ClosePoint until) {
 assert(!pthread_create(&threads[i],NULL,close_step,(void *)(uintptr_t)i));
 await(until);
}
static void join(enum CloseActor i) {
 assert(!pthread_join(threads[i],NULL));
}

static void run_close_schedule(void) {
 close_running=true;
 launch(WORKER,ADMITTED);
 launch(OWNER,DRAIN_WAIT);
 launch(EARLY,LINKED);
 launch(RETRY,RETRY_CAS);
 launch(PARKED,PARKED_WAIT);
 release(RETRY_CAS);
 await(RETRY_WAIT);
 launch(IN_FLIGHT,FINAL_CAS);
 assert(qq_at_ld(address)==(CLOSED|1));
 release(ADMITTED);
 await(PUBLISHED);

 // Completion is observable even while enrolled followers await notification.
 assert(qq_at_ld(closing)==2 && !qq_at_ld(mh) && !qq_at_ld(ch));
 assert(!pthread_create(&threads[LATE],NULL,close_step,(void *)(uintptr_t)LATE));
 join(LATE);
 release(FINAL_CAS);
 join(IN_FLIGHT);

 release(PUBLISHED);
 await(OWNER_UNLOCKED);
 join(RETRY);
 assert(!followers[RETRY].freed);
 release(OWNER_UNLOCKED);
 join(OWNER);
 release(LINKED);
 join(EARLY);
 join(PARKED);
 join(WORKER);
 close_running=false;

 assert(followers[EARLY].waits==0 && followers[RETRY].waits>=1 && followers[PARKED].waits>=2);
 assert(followers[RETRY].tries==2 && followers[IN_FLIGHT].tries==1 && !followers[IN_FLIGHT].link);
 for (enum CloseActor i=EARLY;i<=IN_FLIGHT;i++) {
  assert(followers[i].freed==3 && followers[i].signals==(i!=IN_FLIGHT));
 }
 puts("3 followers notified, registration retry and publication race, spurious wake and late close");
}
