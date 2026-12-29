#!/usr/bin/env python3
"""Exercise the Wasm ABI evidence used by the shared MIR gate."""
import json
import unittest

from mir_wasm_exports import ABI, EXPORTS, check_abi

HEADER = b"\0asm\1\0\0\0"
SIDECAR = json.dumps(ABI, separators=(",", ":")).encode()


def sized(data):
    length = len(data)
    parts = bytearray()
    while length >= 128:
        parts.append(128 | (length & 127))
        length >>= 7
    return bytes(parts) + bytes([length]) + data


def custom(name, data=b""):
    return b"\0" + sized(sized(name) + data)


def abi_section(data=SIDECAR):
    return custom(b"qq.abi", data)


def exports(entries):
    payload = bytes([len(entries)]) + b"".join(sized(name) + bytes([kind, 0]) for name, kind in entries)
    return b"\x07" + sized(payload)


FIXTURE_EXPORTS = ((b"memory", 2), *((name.encode(), 0) for name in EXPORTS))


class MirWasmMetadata(unittest.TestCase):
    def test_matching_images_allow_other_custom_sections(self):
        marker = custom(b"other", b"arbitrary")
        native = HEADER + exports(FIXTURE_EXPORTS)
        check_abi(SIDECAR, native + marker + abi_section(), native + abi_section() + marker)

    def test_custom_name_cannot_cross_section_boundary(self):
        truncated = b"\0" + sized(b"\x02x")
        with self.assertRaisesRegex(ValueError, "truncated Wasm name"):
            check_abi(SIDECAR, HEADER + truncated + abi_section())

    def test_each_image_requires_one_identical_abi(self):
        good = HEADER + abi_section()
        for image, error in (
            (HEADER + custom(b"other"), "one Wasm export ABI section, got 0"),
            (good + abi_section(), "one Wasm export ABI section, got 2"),
            (HEADER + abi_section(SIDECAR + b"\n"), "embedded ABI differs"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                check_abi(SIDECAR, good, image)

    def test_sidecar_and_images_can_agree_on_wrong_manifest(self):
        for field, before, after in (
            ("signedness", b'"qq":"u64"', b'"qq":"i64"'),
            ("wasm width", b'"wasm":"i64"', b'"wasm":"i32"'),
            ("result", b'"result":{"qq":"u32"', b'"result":{"qq":"i32"'),
            ("js type", b'"js":"bigint"', b'"js":"number"'),
            ("param name", b'"name":"a"', b'"name":"b"'),
            ("schema bool", b'"schema":1', b'"schema":true'),
            ("schema float", b'"schema":1', b'"schema":1.0'),
        ):
            wrong = SIDECAR.replace(before, after, 1)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "export ABI differs from the fixture"):
                check_abi(wrong, HEADER + abi_section(wrong), HEADER + abi_section(wrong))

    def test_export_table_agrees_with_metadata(self):
        memory, *functions = FIXTURE_EXPORTS
        for entries, message in (
            (tuple(functions), "requires a memory export"),
            (((b"memory", 0), *functions), "requires a memory export"),
            ((memory, *functions[1:]), "requires function exports"),
            ((memory, (functions[0][0], 3), *functions[1:]), "requires function exports"),
            ((memory, *functions, memory), "duplicate Wasm export"),
        ):
            with self.subTest(entries=entries), self.assertRaisesRegex(ValueError, message):
                check_abi(SIDECAR, HEADER + exports(entries) + abi_section())

    def test_duplicate_abi_key_is_rejected(self):
        duplicate = SIDECAR.replace(b'"schema":1', b'"schema":1,"schema":1', 1)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            check_abi(duplicate, HEADER + abi_section(duplicate))


if __name__ == "__main__":
    unittest.main()
