enum { IDLE_LIMIT = 64, PEAK = IDLE_LIMIT + 16 };

static size_t cached_gates(void) {
    size_t count = 0;
    for (qq_signal_accept_gate_node *n = qq_signal_accept_free_nodes; n; n = n->next) {
        if (++count > IDLE_LIMIT) break;
    }
    return count;
}

int main(void) {
    int fds[PEAK];
    qq_signal_accept_gate_node *gates[PEAK];
    for (int i = 0; i < PEAK; i++) {
        fds[i] = socket(AF_INET, SOCK_STREAM, 0);
        if (fds[i] < 0) return 1;
    }
    int alias = dup(fds[0]);
    uint64_t a, b, da, db, oa, ob;
    if (alias < 0 || !qq_signal_accept_identity(fds[0], &a, &b) ||
        !qq_signal_accept_identity(alias, &da, &db) || a != da || b != db) return 8;
    close(alias);
    if (!qq_signal_accept_identity(fds[1], &oa, &ob) || (a == oa && b == ob)) return 9;
    for (int i = 0; i < PEAK; i++) {
        if (!qq_signal_accept_gate_acquire(fds[i], &gates[i])) return 2;
    }
    for (int i = 0; i < PEAK; i++) {
        if (!qq_signal_accept_gate_release(gates[i])) return 3;
    }
    if (cached_gates() != IDLE_LIMIT) return 4;

    qq_signal_accept_gate_node *head = qq_signal_accept_free_nodes, *gate = NULL;
    if (!qq_signal_accept_gate_acquire(fds[0], &gate) || gate != head) return 5;
    if (cached_gates() != IDLE_LIMIT - 1) return 6;
    if (!qq_signal_accept_gate_release(gate) || cached_gates() != IDLE_LIMIT) return 7;
    for (int i = 0; i < PEAK; i++) close(fds[i]);
    return 0;
}
