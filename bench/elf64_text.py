"""Read the file range and entry point of a compiler-emitted ELF64 .text section."""

import struct


HEADER_SIZE = 64
SECTION_SIZE = 64


def _text_section(data: bytes) -> tuple[int, int, int]:
    if len(data) < HEADER_SIZE or data[:7] != b"\x7fELF\x02\x01\x01":
        raise ValueError("expected little-endian ELF64")
    table = struct.unpack_from("<Q", data, 40)[0]
    stride, count, strings = struct.unpack_from("<HHH", data, 58)
    if (table < HEADER_SIZE or stride < SECTION_SIZE or not 0 < strings < count
            or table + count * stride > len(data)):
        raise ValueError("invalid ELF64 section table")
    string_header = table + strings * stride
    kind = struct.unpack_from("<I", data, string_header + 4)[0]
    start, length = struct.unpack_from("<QQ", data, string_header + 24)
    end = start + length
    if kind != 3 or start < HEADER_SIZE or not length or end > len(data):
        raise ValueError("invalid ELF64 section name table")
    result = None
    for index in range(count):
        header = table + index * stride
        name, kind = struct.unpack_from("<II", data, header)
        if name >= length or not data.startswith(b".text\0", start + name, end):
            continue
        flags, address, offset, size = struct.unpack_from("<QQQQ", data, header + 8)
        if kind != 1 or flags & 6 != 6 or offset < HEADER_SIZE or not size or offset + size > len(data):
            raise ValueError("invalid ELF64 .text range")
        if result is not None:
            raise ValueError("multiple ELF64 .text sections")
        result = address, offset, size
    if result is None:
        raise ValueError("ELF64 .text section not found")
    return result


def parse_elf64_text(data: bytes) -> tuple[int, int]:
    _, offset, size = _text_section(data)
    return offset, size


def text_entry_range(data: bytes) -> tuple[int, int]:
    """Return the file offsets of .text and its aligned four-byte entry."""
    address, offset, size = _text_section(data)
    entry = struct.unpack_from("<Q", data, 24)[0] - address
    if not 0 <= entry <= size - 4 or entry % 4:
        raise ValueError("ELF64 entry has no aligned word in .text")
    return offset, offset + entry


def text_entry_word(data: bytes) -> int:
    start, entry = text_entry_range(data)
    return (entry - start) // 4
