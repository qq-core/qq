#!/usr/bin/env python3
"""Check ELF metadata used to compare verified and executed MIR code."""

import struct
import subprocess
import sys
import unittest

from elf64_text import parse_elf64_text, text_entry_range, text_entry_word
from validate_bins import wrap_raw_elf64


class TextSection(unittest.TestCase):
    def setUp(self):
        self.code = b"code range!!"
        self.image = wrap_raw_elf64(self.code, 183)
        sections = struct.unpack_from("<Q", self.image, 40)[0]
        self.text = sections + 64
        self.strings = self.text + 64

    def with_fields(self, *fields):
        image = bytearray(self.image)
        for fmt, position, value in fields:
            struct.pack_into(fmt, image, position, value)
        return bytes(image)

    def test_text_and_entry(self):
        address = 0x210000
        image = self.with_fields(("<Q", self.text + 16, address), ("<Q", 24, address + 8))
        offset, size = parse_elf64_text(image)
        self.assertEqual(image[offset:offset + size], self.code)
        self.assertEqual(text_entry_range(image), (offset, offset + 8))
        self.assertEqual(text_entry_word(image), 2)
        for entry, size in ((1, 12), (12, 12), (8, 9)):
            with self.subTest(entry=entry):
                with self.assertRaisesRegex(ValueError, "entry has no aligned word"):
                    text_entry_range(self.with_fields(("<Q", 24, entry), ("<Q", self.text + 32, size)))

    def test_name_stays_in_its_table(self):
        # Leave the filename bytes in place and declare a table ending before the terminator.
        shortened = self.with_fields(("<Q", self.strings + 32, len(b"\0.text")))
        for read in (parse_elf64_text, text_entry_range):
            with self.subTest(read=read.__name__):
                with self.assertRaisesRegex(ValueError, "ELF64 .text section not found"):
                    read(shortened)

    def test_code_and_header_stay_in_the_file(self):
        controls = (
            (self.image[:-1], "invalid ELF64 section table"),
            (self.with_fields(("<Q", self.strings + 32, len(self.image))), "invalid ELF64 section name table"),
            (self.with_fields(("<Q", self.text + 32, len(self.image))), "invalid ELF64 .text range"),
            (self.with_fields(("<Q", self.text + 8, 2)), "invalid ELF64 .text range"),
        )
        for image, message in controls:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    parse_elf64_text(image)

    def test_duplicate_text_is_ambiguous(self):
        image = self.with_fields(("<H", 60, 4)) + self.image[self.text:self.strings]
        for read in (parse_elf64_text, text_entry_range):
            with self.subTest(read=read.__name__):
                with self.assertRaisesRegex(ValueError, "multiple ELF64 .text sections"):
                    read(image)


if __name__ == "__main__":
    if __debug__:
        subprocess.run([sys.executable, "-B", "-O", __file__, *sys.argv[1:]], check=True, timeout=15)
    unittest.main()
