def suites(c):
    return [
        ("test_branch_peer_inference", c.both),
        ("test_branch_literal_peers", c.both),
        ("test_recursive_branch_returns", c.both),
    ]
