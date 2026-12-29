#!/usr/bin/env python3
"""Check the metadata read by the standalone Wasm parity host."""

import subprocess
import sys
import unittest

from wasm_parity import bindings, function_count
from wasm_sections import imports, receipt_counts

HEADER = b"\0asm\1\0\0\0"


def sized(data):
    return bytes([len(data)]) + data


def section(kind, data):
    return bytes([kind]) + sized(data)


def export(symbol, kind=0, index=b"\x00"):
    return sized(symbol) + bytes([kind]) + index


def error_names(data):
    return section(0, sized(b"qq.errors") + data)


class ParityMetadata(unittest.TestCase):
    def test_bindings(self):
        ordinary = export(b"memory", kind=2) + export(b"main")
        initializer = export(b"__qq_init", index=b"\x81\x01")
        exports = section(7, b"\x03" + ordinary + initializer)
        self.assertEqual(bindings(HEADER + section(7, b"\x02" + ordinary)), (False, {}))
        self.assertEqual(bindings(HEADER + exports + error_names(b'{"7":"missing"}')), (True, {"7": "missing"}))

    def test_section_boundaries(self):
        # A following custom section must not supply bytes to finish an earlier field.
        following = section(0, sized(b"other"))
        for kind, payload, message in (
            (0, b"\x02x", "truncated Wasm name"),
            (7, b"", "truncated Wasm integer"),
            (7, b"\x01\x05x", "truncated Wasm name"),
            (7, b"\x01" + sized(b"main"), "missing Wasm export kind"),
            (7, b"\x01" + export(b"main", index=b"\x80"), "truncated Wasm integer"),
            (7, b"\x00\x00", "trailing Wasm exports"),
        ):
            with self.subTest(kind=kind, payload=payload):
                with self.assertRaisesRegex(ValueError, message):
                    bindings(HEADER + section(kind, payload) + following)

    def test_function_declarations(self):
        following = section(0, sized(b"other"))
        self.assertEqual(function_count(HEADER + section(3, b"\x02\x00\x81\x01") + following), 2)
        self.assertEqual(function_count(HEADER + section(3, b"\x00")), 0)
        for payload, message in (
            (b"", "truncated Wasm integer"),
            (b"\x01\x80", "truncated Wasm integer"),
            (b"\x00\x00", "trailing Wasm function declarations"),
        ):
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(ValueError, message):
                    function_count(HEADER + section(3, payload) + following)
        with self.assertRaisesRegex(ValueError, "duplicate Wasm section 3"):
            function_count(HEADER + section(3, b"\x00") * 2)

    def test_receipt_counts(self):
        # A padded call index, a float full of opcode bytes and 17 locals
        # distinguish instruction counts from raw byte counts.
        prefix = (HEADER + section(1, b"\x01\x60\x00\x00") + section(3, b"\x02\x00\x00")
                  + section(4, b"\x01\x70\x00\x01"))
        first = sized(b"\x01\x11\x7f\x43\x10\x11\x0c\x0e\x1a\x10\x81\x00\x41\x00\x11\x00\x00\x0b")
        second = sized(b"\x00\x02\x40\x41\x00\x0d\x00\x41\x00\x0e\x01\x00\x01\x0b\x0b")
        self.assertEqual(receipt_counts(prefix + section(10, b"\x02" + first + second)), (2, 13, 3, 0, 1))
        # An END byte consumed as a constant cannot also end the body.
        with self.assertRaisesRegex(ValueError, "missing Wasm function end"):
            receipt_counts(prefix + section(10, b"\x02" + sized(b"\x00\x41\x0b") + second))

    def test_host_imports(self):
        def fixture(module, descriptor):
            return HEADER + section(2, b"\x01" + sized(module) + sized(b"args_len") + descriptor)

        function = b"\x00\x00"
        self.assertEqual(imports(fixture(b"env", function), "env"), {"args_len"})
        for module, descriptor, message in (
            (b"other", function, r"other\.args_len of kind 0"),
            (b"env", b"\x02\x00\x01", r"env\.args_len of kind 2"),
        ):
            with self.subTest(module=module, descriptor=descriptor):
                with self.assertRaisesRegex(ValueError, message):
                    imports(fixture(module, descriptor), "env")

    def test_initializer_must_identify_one_function(self):
        for payload in (b"\x01" + export(b"__qq_init", kind=2), b"\x02" + export(b"__qq_init") * 2):
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(ValueError, "invalid Wasm initializer export"):
                    bindings(HEADER + section(7, payload))


if __name__ == "__main__":
    if __debug__:
        subprocess.run([sys.executable, "-B", "-O", __file__, *sys.argv[1:]], check=True)
    unittest.main()
