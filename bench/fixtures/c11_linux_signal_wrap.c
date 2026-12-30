#define main qq_generated_main
#include "c11_linux_signal_stack.c"
#undef main

static pthread_t origin;
static int fail_main, fail_worker, report_short;
static _Alignas(16) unsigned char host_stack[192 * 1024];
extern int __real_sigaltstack(const stack_t *, stack_t *);

int __wrap_sigaltstack(const stack_t *in, stack_t *out) {
    int main_thread = pthread_equal(pthread_self(), origin);
    if (in && (main_thread ? fail_main : fail_worker)) {
        errno = EPERM;
        return -1;
    }
    int result = __real_sigaltstack(in, out);
    if (!result && out && main_thread && report_short)
        out->ss_size = 32;
    return result;
}

static void *external_worker(void *arg) { return arg; }

static int check_small_external_thread(void) {
    pthread_attr_t attr;
    pthread_t tid;
    long minimum = sysconf(_SC_THREAD_STACK_MIN);
    if (minimum <= 0 || pthread_attr_init(&attr)) return 3;
    int result = pthread_attr_setstacksize(&attr, (size_t)minimum + 32 * 1024);
    if (!result) result = pthread_create(&tid, &attr, external_worker, NULL);
    pthread_attr_destroy(&attr);
    if (result || pthread_join(tid, NULL)) return 4;
    puts("small external thread joined");
    return 0;
}

int main(int argc, char **argv) {
    origin = pthread_self();
    if (argc != 2) return 2;
    if (!strcmp(argv[1], "small-external")) return check_small_external_thread();
    fail_main = !strcmp(argv[1], "main") || !strcmp(argv[1], "both");
    fail_worker = !strcmp(argv[1], "worker") || !strcmp(argv[1], "both");
    report_short = !strcmp(argv[1], "host-short");
    int has_prior = report_short || !strcmp(argv[1], "host");
    if (has_prior) {
        stack_t stack = {.ss_sp = host_stack, .ss_size = sizeof(host_stack)};
        if (__real_sigaltstack(&stack, NULL)) return 5;
    }
    struct sigaction before, after;
    if (sigaction(SIGTERM, NULL, &before)) return 6;
    int rc = qq_generated_main(!strcmp(argv[1], "normal") ? 1 : argc, argv);
    if (rc) return rc;
    if (sigaction(SIGTERM, NULL, &after)) return 7;
    if (fail_main || report_short) {
        if (after.sa_handler != before.sa_handler || after.sa_flags != before.sa_flags) return 8;
    } else if (!(after.sa_flags & SA_ONSTACK)) return 9;
    if (has_prior) {
        stack_t cur;
        if (__real_sigaltstack(NULL, &cur) || cur.ss_sp != host_stack || cur.ss_size != sizeof(host_stack)) return 10;
    }
    return 0;
}
