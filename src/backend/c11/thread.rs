use super::Used;
use crate::mir::RuntimeFn::{ThreadJoin, ThreadSpawn};

pub(super) fn emit(s: &mut String, u: &Used) {
    if !u.any(&[ThreadSpawn, ThreadJoin]) {
        return;
    }
    if u.has(ThreadSpawn) {
        s.push_str("#define QQ_THREAD_SPAWN 1\n");
    }
    if u.has(ThreadJoin) {
        s.push_str("#define QQ_THREAD_JOIN 1\n");
    }
    s.push_str(super::embedded_runtime(include_str!("../../../selfhost/src/cgen_thread.qq")));
}
