use super::Used;
use crate::mir::RuntimeFn;

pub(super) fn emit_sigpipe(s: &mut String, u: &Used) {
    // A caught disposition resets on exec. An inherited SIG_IGN must stay ignored.
    s.push_str("#ifdef SIGPIPE\n");
    if u.launches_child() {
        s.push_str(" struct sigaction sa = {0}, old; sa.sa_handler = qq_pipe; sigemptyset(&sa.sa_mask); sa.sa_flags = SA_RESTART;\n");
        s.push_str(" if (!sigaction(SIGPIPE, &sa, &old) && old.sa_handler == SIG_IGN) signal(SIGPIPE, SIG_IGN);\n");
    } else {
        s.push_str(" signal(SIGPIPE, SIG_IGN);\n");
    }
    s.push_str("#endif\n");
}

pub(super) fn helper_name(func: RuntimeFn) -> &'static str {
    match func {
        RuntimeFn::SignalInstall => "qq_signal_install",
        RuntimeFn::SignalTake => "qq_signal_take",
        RuntimeFn::ResetChildSignal => "qq_signal_reset_chld",
        _ => unreachable!(),
    }
}

pub(super) fn emit_runtime_helpers(s: &mut String, u: &Used, library: bool) {
    use RuntimeFn::*;
    if u.has(ResetChildSignal) {
        s.push_str(super::embedded_runtime(include_str!("../../../selfhost/src/cgen_child_signal.qq")));
    }
    if !u.any(&[SignalInstall, SignalTake]) {
        return;
    }
    if library {
        if u.has(SignalInstall) {
            s.push_str("static uint64_t qq_signal_install(void) { return 0; }\n");
        }
        if u.has(SignalTake) {
            s.push_str("static uint64_t qq_signal_take(void) { return 0; }\n");
        }
        return;
    }
    if !u.has(SignalInstall) {
        if u.has(SignalTake) {
            s.push_str("static uint64_t qq_signal_take(void) { return 0; }\n");
        }
        return;
    }
    if u.has(SignalTake) {
        s.push_str("#define QQ_SIGNAL_TAKE_USED 1\n");
    }
    if u.has(TcpAccept) {
        s.push_str("#define QQ_SIGNAL_ACCEPT 1\n");
    }
    if u.any(&[TcpAccept, PollFds, Reactor]) {
        s.push_str("#define QQ_SIGNAL_WAKE 1\n");
    }
    s.push_str(super::embedded_runtime(include_str!("../../../selfhost/src/cgen_signal_stack.qq")));
    s.push_str(super::embedded_runtime(include_str!("../../../selfhost/src/cgen_signal_runtime.qq")));
}

pub(super) fn emit_accept_helper(s: &mut String) {
    s.push_str(super::embedded_runtime(include_str!("../../../selfhost/src/cgen_signal_accept.qq")));
}
