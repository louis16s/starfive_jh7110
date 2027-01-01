"""Check both GPT copies on the packaged image and on the resized guest disk."""
import struct
import uuid
import zlib

ESP = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
LINUX = "0fc63daf-8483-4772-8e79-3d69d8477de4"
SECTOR = 512


def require(ok, message):
    if not ok:
        raise ValueError(message)


def table(stream, index, other):
    stream.seek(index * SECTOR)
    header = bytearray(stream.read(SECTOR))
    fields = struct.unpack_from("<8sIIIIQQQQ16sQIII", header)
    magic, version, size, crc, _, current, backup, first, last, guid, lba, count, stride, checksum = fields
    struct.pack_into("<I", header, 16, 0)
    require((magic, version, size, current, backup) == (b"EFI PART", 0x10000, 92, index, other)
            and zlib.crc32(header[:size]) == crc, f"invalid GPT header at LBA {index}")
    require((count, stride) == (128, 128) and lba == (2 if index == 1 else index - 32)
            and 34 <= first < last <= max(index, other) - 33, "bad GPT bounds")
    stream.seek(lba * SECTOR)
    entries = stream.read(count * stride)
    require(len(entries) == count * stride and zlib.crc32(entries) == checksum, "bad GPT table CRC")
    return guid, first, last, entries


def partitions(disk, size=None):
    if size is None:
        size = disk.stat().st_size
    require(size >= 1024**2 and size % SECTOR == 0, "invalid disk length")
    backup = size // SECTOR - 1
    with disk.open("rb") as stream:
        mbr = stream.read(SECTOR)
        require(mbr[510:] == b"\x55\xaa" and mbr[450] == 0xee, "missing protective MBR")
        main = table(stream, 1, backup)
        require(main == table(stream, backup, 1), "GPT copies differ")
    guid, first, last, entries = main
    require(not any(entries[256:]), "unexpected extra partition")
    require(guid != bytes(16), "empty GPT disk GUID")
    ids = {guid, bytes(16)}
    result = []
    for offset, expected in ((0, ESP), (128, LINUX)):
        part_type, ident, start, end = struct.unpack_from("<16s16sQQ", entries, offset)
        require(str(uuid.UUID(bytes_le=part_type)) == expected and ident not in ids
                and first <= start <= end <= last, "wrong partition type, bounds or PARTUUID")
        ids.add(ident)
        result.append((start * SECTOR, (end + 1 - start) * SECTOR, str(uuid.UUID(bytes_le=ident))))
        first = end + 1
    return result
