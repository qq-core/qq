"""Check two atomic gate operations for every initial 64-bit word."""
import json
import re

from torture_output import run_cmd

DRIVER = """import _core_unsafe as raw
import std/cell

extern nondet_uint() uint uses mem
extern gate_schedule(run fn(uint,uint) bool,p,start uint) uses mem

_action(p,op uint) bool uses mem sync:
 g=p as *cell.SyncCell<uint>
 if op==0: return raw.enter(g)
 raw.seal(g)
 false

main() uses mem sync:
 start=nondet_uint()
 g=raw.word_new(start)
 gate_schedule(_action,&g as uint,start)
"""

# In these schedules a competitor runs to completion before the first
# load, before the first CAS, or after the first call. One competing
# update permits at most one retry. The separate shutdown scan covers
# departures, resource teardown, waiting and wakeups with small counts.
MODEL = r"""#include <stdbool.h>
#include <stdint.h>

#define CLOSED (UINT64_C(1)<<63)
#define PROVE(c, detail) __CPROVER_assert((c), detail)
enum { ENTER, SEAL };

extern unsigned char nondet_schedule(void);
static bool (*action)(uint64_t,uint64_t);
static uint64_t address, word, applied;
static unsigned kind[2], actor, pause_at, boundary;
static bool started, admitted[2];

static void other(void) {
 started=true;
 actor=1;
 admitted[1]=action(address,kind[1]);
 actor=0;
}

static void before_atomic(uint64_t p) {
 PROVE(p==address, "both operations use the original gate");
 if (!started && boundary++==pause_at) other();
}

static uint64_t gate_load(uint64_t p) {
 before_atomic(p);
 return word;
}

static uint64_t gate_compare(uint64_t p, uint64_t expected, uint64_t desired) {
 before_atomic(p);
 uint64_t old=word;
 if (old==expected) {
  uint64_t bit=UINT64_C(1)<<actor;
  PROVE(!(applied&bit), "one successful update per call");
  PROVE(old<CLOSED, "closed state has no successful updates");
  if (kind[actor]==SEAL) {
   PROVE(desired==(old|CLOSED), "sealing preserves all live slots");
  } else {
   PROVE(old<CLOSED-1 && desired==old+1, "admission reserves one available slot");
  }
  applied|=bit;
  word=desired;
 }
 return old;
}

#define qq_at_ld(p) gate_load(p)
#define qq_cas(p,e,d) gate_compare(p,e,d)

void gate_schedule(bool (*run)(uint64_t,uint64_t),uint64_t p,uint64_t start) {
 action=run;
 address=p;
 PROVE(!(p&7), "the gate uses aligned C11 atomics");
 PROVE(*(const uint64_t *)(uintptr_t)p==start, "generated gate retains the initial word");
 word=start;
 pause_at=nondet_schedule();
 __CPROVER_assume(pause_at<=2);
 kind[0]=nondet_schedule()&1;
 kind[1]=nondet_schedule()&1;
 admitted[0]=run(p,kind[0]);
 if (!started) other();
 unsigned count=0;
 for (unsigned i=0;i<2;i++) {
  PROVE(admitted[i]==(kind[i]==ENTER && ((applied>>i)&1)), "the result matches its own admission");
  count+=admitted[i];
 }
 uint64_t available=start<CLOSED-1 ? CLOSED-1-start : 0;
 PROVE(count<=available, "admissions stay within capacity");
 if (kind[0]==ENTER && kind[1]==ENTER) {
  PROVE(count==(available<2 ? available : 2), "an open gate retries after contention");
  applied=0;
  kind[0]=SEAL;
  run(p,SEAL);
 }
 uint64_t final=gate_load(p);
 PROVE(final==(CLOSED|((start&~CLOSED)+count)), "final word accounts for both admissions");
 applied=0;
 kind[0]=ENTER;
 PROVE(!run(p,ENTER) && gate_load(p)==final, "a post-seal attempt cannot change the count");
}
"""

PROPERTIES = {
    "both operations use the original gate",
    "one successful update per call",
    "closed state has no successful updates",
    "sealing preserves all live slots",
    "admission reserves one available slot",
    "the gate uses aligned C11 atomics",
    "generated gate retains the initial word",
    "the result matches its own admission",
    "admissions stay within capacity",
    "an open gate retries after contention",
    "final word accounts for both admissions",
    "a post-seal attempt cannot change the count",
}


def install_copy_model(text, copy):
    builtin = list(re.finditer(
        r"^#define memcpy __builtin_memcpy\n#define memmove __builtin_memmove$", text, re.M
    ))
    # The fallback header block inside the builtin preamble ends at #endif.
    hosted = list(re.finditer(
        r"^#include <stdint.h>\n#include <stdbool.h>\n#include <stddef.h>\n"
        r"#include <string.h>\n#include <stdio.h>\n#include <stdlib.h>\n(?!#endif\b)", text, re.M
    ))
    if len(builtin) == 1 and not hosted:
        start, end = builtin[0].span()
        return text[:start] + copy + text[end:]
    if len(hosted) == 1 and not builtin:
        end = hosted[0].end()
        return text[:end] + copy + "\n" + text[end:]
    raise ValueError("unrecognized C11 copy preamble")


def model(text, copy):
    for name, operation in (("qq_at_ld", "load"), ("qq_cas", "compare_exchange")):
        want = "__ATOMIC_SEQ_CST" if operation == "load" else "__ATOMIC_SEQ_CST,__ATOMIC_SEQ_CST"
        pattern = rf"^static inline uint64_t {name}\([^\n]+__atomic_{operation}_n\([^\n]+{want}[^\n]+$"
        if len(re.findall(pattern, text, flags=re.M)) != 1 or text.count(name + "(") != 2:
            raise ValueError(f"unrecognized C11 gate {operation}")
    text = install_copy_model(text, copy)
    text, hooks = re.subn(r'^extern [^\n]*QQ_SYM\("gate_schedule"\);$',
                         lambda m: MODEL + "\n" + m[0], text, flags=re.M)
    if hooks != 1 or text.count('QQ_SYM("nondet_uint")') != 1:
        raise ValueError("unrecognized C11 gate fixture")
    return re.sub(r"signal\(SIGPIPE, ?SIG_IGN\);", "", text)


def emit(folder, compiler, flags, copy):
    (folder / "main.qq").write_text(DRIVER, encoding="utf-8")
    command = [str(compiler), "build", "--release", "-t", "c11", *flags, "-o", "gate.c", "main.qq"]
    rc, out, err, expired = run_cmd(command, 90, folder)
    if rc or expired or err:
        raise ValueError(f"gate pair emitter {compiler.name}: exit={rc} timeout={expired}\n{out[-1000:]}{err}")
    c = model((folder / "gate.c").read_text(encoding="utf-8"), copy)
    (folder / "gate-model.c").write_text(c, encoding="utf-8")


def prove(folder):
    command = ["cbmc", "gate-model.c", "--mm", "sc", "--object-bits", "12", "--slice-formula",
               "--unwind", "3", "--unwindset", "slot_move.0:26,slot_move.1:26", "--unwinding-assertions",
               "--bounds-check", "--pointer-check", "--pointer-overflow-check", "--json-ui"]
    rc, out, err, expired = run_cmd(command, 90, folder)
    if expired or err:
        raise ValueError(f"gate pair solver exit={rc} timeout={expired}\n{out[-1000:]}{err}")
    rows = json.loads(out)
    results = [p for row in rows for p in row.get("result", ())]
    status = [row["cProverStatus"] for row in rows if "cProverStatus" in row]
    for row in rows:
        msg = row.get("messageText", "")
        if "no body for function" in msg and not any(
            re.search(rf"\b{name}\b", msg) for name in ("nondet_uint", "nondet_schedule")
        ):
            raise ValueError(f"incomplete gate pair model: {msg}")
    if not PROPERTIES.issubset({p["description"] for p in results}):
        raise ValueError("incomplete gate pair obligations")
    failures = [p["description"] for p in results if p["status"] != "SUCCESS"]
    if rc or status != ["success"] or failures:
        raise ValueError(f"gate pair proof exit={rc} status={status}: {failures}")
    return len(results)


def check(folder, compiler, flags, copy):
    emit(folder, compiler, flags, copy)
    print(f"PASS {compiler.name} gate_pair with {prove(folder)} checked properties")
