"""Register the paired record slot diagnostic regression."""


def suites(c):
    return [("test_record_slot_locations", c.both)]
