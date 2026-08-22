"""Round-trip tests for the qcow2 reader.

Rather than depend on a multi-hundred-megabyte download, these build qcow2
images by hand with known contents and check the conversion reproduces them
byte for byte. Every cluster type the reader supports is covered: normal,
unallocated, explicitly-zero, and zlib-compressed.
"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.esxi.qcow2 import (  # noqa: E402
    Qcow2Error,
    Qcow2Reader,
    build_flat_descriptor,
    convert_to_raw,
)

CLUSTER_BITS = 16
CLUSTER = 1 << CLUSTER_BITS          # 64 KiB
L2_ENTRIES = CLUSTER // 8            # 8192
COPIED = 1 << 63
COMPRESSED = 1 << 62
ZERO = 1 << 0


def build_qcow2(path: Path, clusters: list, virtual_clusters: int | None = None) -> bytes:
    """Write a minimal but valid qcow2 v3 file.

    `clusters` is a list of entries, one per virtual cluster:
        bytes            -> stored as a normal data cluster
        None             -> unallocated (reads as zeros)
        "zero"           -> explicit zero cluster
        ("gz", bytes)    -> zlib-compressed cluster

    Returns the raw image the file should decode to.
    """
    count = virtual_clusters or len(clusters)
    virtual_size = count * CLUSTER

    # Layout: 0 header | 1 refcount table | 2 L1 table | 3 L2 table | 4+ data
    l1_offset = 2 * CLUSTER
    l2_offset = 3 * CLUSTER
    data_start = 4 * CLUSTER

    body = bytearray()
    l2 = [0] * L2_ENTRIES
    expected = bytearray()

    next_offset = data_start
    for index, entry in enumerate(clusters):
        if entry is None:
            expected += b"\0" * CLUSTER
            continue
        if entry == "zero":
            l2[index] = ZERO | COPIED
            expected += b"\0" * CLUSTER
            continue

        if isinstance(entry, tuple) and entry[0] == "gz":
            payload = entry[1].ljust(CLUSTER, b"\0")[:CLUSTER]
            blob = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS).compress(payload)
            blob += zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS).flush()
            # Recompress in one shot -- simpler and matches what qemu writes.
            comp = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
            blob = comp.compress(payload) + comp.flush()

            offset = next_offset                       # already 512-aligned
            sectors = (len(blob) + 511) // 512 - 1
            offset_bits = 62 - (CLUSTER_BITS - 8)      # 54
            l2[index] = COMPRESSED | (sectors << offset_bits) | offset

            pad = (-len(blob)) % CLUSTER
            body += blob + b"\0" * pad
            next_offset += len(blob) + pad
            expected += payload
            continue

        payload = bytes(entry).ljust(CLUSTER, b"\0")[:CLUSTER]
        l2[index] = COPIED | next_offset
        body += payload
        next_offset += CLUSTER
        expected += payload

    header = struct.pack(
        ">4sIQIIQIIQQIIQ",
        b"QFI\xfb",
        3,                    # version
        0, 0,                 # backing file offset/size
        CLUSTER_BITS,
        virtual_size,
        0,                    # crypt method
        1,                    # l1_size
        l1_offset,
        CLUSTER,              # refcount table offset (cluster 1)
        1,                    # refcount table clusters
        0, 0,                 # snapshots
    )
    header += struct.pack(">QQQII", 0, 0, 0, 4, 112)   # v3 tail
    header = header.ljust(CLUSTER, b"\0")

    image = bytearray()
    image += header
    image += b"\0" * CLUSTER                            # refcount table
    image += struct.pack(">Q", COPIED | l2_offset).ljust(CLUSTER, b"\0")   # L1
    image += struct.pack(">%dQ" % L2_ENTRIES, *l2)      # L2
    image += body

    path.write_bytes(bytes(image))
    return bytes(expected).ljust(virtual_size, b"\0")[:virtual_size]


# ------------------------------------------------------------------- tests

def test_reads_header(tmp_path):
    src = tmp_path / "a.qcow2"
    build_qcow2(src, [b"A" * CLUSTER])
    with Qcow2Reader(src) as reader:
        assert reader.version == 3
        assert reader.cluster_size == CLUSTER
        assert reader.virtual_size == CLUSTER
        assert reader.cluster_count == 1


def test_normal_cluster_round_trips(tmp_path):
    src, dst = tmp_path / "a.qcow2", tmp_path / "a.raw"
    expected = build_qcow2(src, [b"HELLO" + b"\xa5" * 100])
    convert_to_raw(src, dst)
    assert dst.read_bytes() == expected


def test_unallocated_and_zero_clusters_become_zeros(tmp_path):
    src, dst = tmp_path / "b.qcow2", tmp_path / "b.raw"
    expected = build_qcow2(src, [b"\x11" * CLUSTER, None, "zero", b"\x44" * CLUSTER])
    convert_to_raw(src, dst)
    raw = dst.read_bytes()

    assert len(raw) == 4 * CLUSTER
    assert raw == expected
    assert raw[0:CLUSTER] == b"\x11" * CLUSTER
    assert raw[CLUSTER : 2 * CLUSTER] == b"\0" * CLUSTER        # unallocated
    assert raw[2 * CLUSTER : 3 * CLUSTER] == b"\0" * CLUSTER    # explicit zero
    assert raw[3 * CLUSTER : 4 * CLUSTER] == b"\x44" * CLUSTER


def test_compressed_cluster_is_inflated(tmp_path):
    src, dst = tmp_path / "c.qcow2", tmp_path / "c.raw"
    payload = bytes(range(256)) * 8          # compresses well, still varied
    expected = build_qcow2(src, [("gz", payload), b"\x77" * CLUSTER])
    convert_to_raw(src, dst)
    raw = dst.read_bytes()

    assert raw == expected
    assert raw[: len(payload)] == payload
    assert raw[CLUSTER : 2 * CLUSTER] == b"\x77" * CLUSTER


def test_trailing_hole_is_padded_to_virtual_size(tmp_path):
    """A disk whose last clusters are empty must still be full size."""
    src, dst = tmp_path / "d.qcow2", tmp_path / "d.raw"
    build_qcow2(src, [b"\x01" * CLUSTER], virtual_clusters=8)
    size = convert_to_raw(src, dst)

    assert size == 8 * CLUSTER
    assert dst.stat().st_size == 8 * CLUSTER
    assert dst.read_bytes()[CLUSTER:] == b"\0" * (7 * CLUSTER)


def test_progress_callback_reaches_the_end(tmp_path):
    src, dst = tmp_path / "e.qcow2", tmp_path / "e.raw"
    build_qcow2(src, [b"x" * CLUSTER] * 3)
    seen = []
    convert_to_raw(src, dst, progress=lambda done, total: seen.append((done, total)))
    assert seen and seen[-1] == (3, 3)


def test_rejects_non_qcow2(tmp_path):
    bogus = tmp_path / "not.qcow2"
    bogus.write_bytes(b"definitely not a disk image" * 10)
    with pytest.raises(Qcow2Error):
        Qcow2Reader(bogus)


def test_rejects_image_with_backing_file(tmp_path):
    """A delta image alone would silently produce a corrupt disk."""
    src = tmp_path / "delta.qcow2"
    build_qcow2(src, [b"z" * CLUSTER])
    data = bytearray(src.read_bytes())
    struct.pack_into(">Q", data, 8, 4096)      # backing_file_offset
    src.write_bytes(bytes(data))

    with pytest.raises(Qcow2Error, match="backing file"):
        Qcow2Reader(src)


# ---------------------------------------------------------------- descriptor

def test_flat_descriptor_matches_disk_size():
    size = 3 * 1024**3
    text = build_flat_descriptor("disk-flat.vmdk", size)

    assert 'RW %d VMFS "disk-flat.vmdk"' % (size // 512) in text
    assert 'createType="vmfs"' in text
    assert "ddb.geometry.heads = \"255\"" in text


def test_flat_descriptor_geometry_is_consistent():
    size = 10 * 1024**3
    text = build_flat_descriptor("d-flat.vmdk", size)
    cylinders = int(
        [l for l in text.splitlines() if "cylinders" in l][0].split('"')[1]
    )
    assert cylinders * 255 * 63 <= size // 512
