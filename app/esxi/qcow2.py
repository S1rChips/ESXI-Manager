"""Minimal qcow2 reader, used to turn cloud images into flat VMDKs.

Debian (and most distributions) publish cloud images as qcow2, but ESXi only
understands VMDK. `qemu-img` is not always installed, so this decodes the format
directly. It implements the read path of the qcow2 v2/v3 specification:
the two-level L1/L2 cluster mapping, zero and unallocated clusters, and
zlib-compressed clusters.

Only reading is supported -- that is all a one-way conversion needs.
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Callable, Iterator

QCOW2_MAGIC = b"QFI\xfb"

L1E_OFFSET_MASK = 0x00FFFFFFFFFFFE00
L2E_OFFSET_MASK = 0x00FFFFFFFFFFFE00
L2E_COMPRESSED = 1 << 62
L2E_ZERO = 1 << 0


class Qcow2Error(RuntimeError):
    """The file is not a qcow2 image we can read."""


class Qcow2Reader:
    """Random-access reader over a qcow2 file."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._fh = self.path.open("rb")
        try:
            self._read_header()
        except Exception:
            self._fh.close()
            raise

    # ---------------------------------------------------------------- header

    def _read_header(self) -> None:
        head = self._fh.read(72)
        if len(head) < 72 or head[:4] != QCOW2_MAGIC:
            raise Qcow2Error("%s is not a qcow2 image." % self.path.name)

        (
            _magic,
            self.version,
            self.backing_file_offset,
            self.backing_file_size,
            self.cluster_bits,
            self.virtual_size,
            self.crypt_method,
            self.l1_size,
            self.l1_table_offset,
            self.refcount_table_offset,
            self.refcount_table_clusters,
            self.nb_snapshots,
            self.snapshots_offset,
        ) = struct.unpack(">4sIQIIQIIQQIIQ", head)

        if self.version not in (2, 3):
            raise Qcow2Error("qcow2 version %d is not supported." % self.version)
        if self.crypt_method != 0:
            raise Qcow2Error("Encrypted qcow2 images are not supported.")
        if self.backing_file_offset:
            raise Qcow2Error(
                "This image has a backing file, so it is only a delta and cannot "
                "be converted on its own."
            )
        if not 9 <= self.cluster_bits <= 21:
            raise Qcow2Error("Unreasonable cluster size in the qcow2 header.")

        self.cluster_size = 1 << self.cluster_bits
        self.l2_entries = self.cluster_size // 8
        # Bits used for the offset inside a compressed-cluster descriptor.
        self._compress_offset_bits = 62 - (self.cluster_bits - 8)
        self._compress_offset_mask = (1 << self._compress_offset_bits) - 1

        self._fh.seek(self.l1_table_offset)
        raw = self._fh.read(self.l1_size * 8)
        self.l1_table = list(struct.unpack(">%dQ" % self.l1_size, raw)) if self.l1_size else []
        self._l2_cache: dict[int, list[int]] = {}

    # ----------------------------------------------------------------- reads

    def _l2_table(self, l2_offset: int) -> list[int]:
        cached = self._l2_cache.get(l2_offset)
        if cached is not None:
            return cached
        self._fh.seek(l2_offset)
        raw = self._fh.read(self.cluster_size)
        table = list(struct.unpack(">%dQ" % self.l2_entries, raw))
        # Cloud images are small; caching every L2 table costs a few MB at most.
        self._l2_cache[l2_offset] = table
        return table

    def read_cluster(self, index: int) -> bytes | None:
        """Return one cluster of data, or None when it reads as all zeros."""
        l1_index, l2_index = divmod(index, self.l2_entries)
        if l1_index >= len(self.l1_table):
            return None

        l1_entry = self.l1_table[l1_index]
        l2_offset = l1_entry & L1E_OFFSET_MASK
        if not l2_offset:
            return None

        entry = self._l2_table(l2_offset)[l2_index]
        if entry == 0:
            return None
        if entry & L2E_COMPRESSED:
            return self._read_compressed(entry)
        if entry & L2E_ZERO:
            return None

        offset = entry & L2E_OFFSET_MASK
        if not offset:
            return None
        self._fh.seek(offset)
        data = self._fh.read(self.cluster_size)
        if len(data) < self.cluster_size:
            data += b"\0" * (self.cluster_size - len(data))
        return data

    def _read_compressed(self, entry: int) -> bytes:
        descriptor = entry & ~(L2E_COMPRESSED | (1 << 63))
        offset = descriptor & self._compress_offset_mask
        sectors = descriptor >> self._compress_offset_bits
        # The stored count is "additional 512-byte sectors", and the run may
        # start mid-sector, so read one extra sector to be safe.
        length = (sectors + 1) * 512 + 512
        self._fh.seek(offset)
        raw = self._fh.read(length)
        # qcow2 stores raw deflate streams, without a zlib header.
        data = zlib.decompressobj(-zlib.MAX_WBITS).decompress(raw, self.cluster_size)
        if len(data) < self.cluster_size:
            data += b"\0" * (self.cluster_size - len(data))
        return data[: self.cluster_size]

    @property
    def cluster_count(self) -> int:
        return (self.virtual_size + self.cluster_size - 1) // self.cluster_size

    def iter_raw(self) -> Iterator[tuple[int, bytes | None]]:
        """Yield (cluster_index, data-or-None) across the whole virtual disk."""
        for index in range(self.cluster_count):
            yield index, self.read_cluster(index)

    def close(self) -> None:
        self._fh.close()

    def __enter__(self) -> "Qcow2Reader":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def convert_to_raw(
    source: str | Path,
    destination: str | Path,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    """Expand a qcow2 image into a flat raw file. Returns the bytes written.

    Holes are written by seeking past them, so on NTFS/ext4 the result stays a
    sparse file and costs little more than the compressed original.
    """
    source, destination = Path(source), Path(destination)
    with Qcow2Reader(source) as reader:
        total = reader.cluster_count
        with destination.open("wb") as out:
            for index, data in reader.iter_raw():
                if data is not None:
                    out.seek(index * reader.cluster_size)
                    out.write(data)
                if progress and (index % 512 == 0 or index == total - 1):
                    progress(index + 1, total)
            # Make the file exactly the virtual size, including a trailing hole.
            out.truncate(reader.virtual_size)
        return reader.virtual_size


# --------------------------------------------------------------------- VMDK

VMDK_DESCRIPTOR = """# Disk DescriptorFile
version=1
encoding="UTF-8"
CID=fffffffe
parentCID=ffffffff
createType="vmfs"

# Extent description
RW {sectors} VMFS "{flat_name}"

# The Disk Data Base
#DDB

ddb.adapterType = "lsilogic"
ddb.geometry.cylinders = "{cylinders}"
ddb.geometry.heads = "255"
ddb.geometry.sectors = "63"
ddb.longContentID = "{content_id}"
ddb.virtualHWVersion = "14"
"""


def build_flat_descriptor(flat_name: str, size_bytes: int) -> str:
    """The small text .vmdk that points ESXi at a flat data file.

    A 'vmfs' extent plus a raw flat file is the simplest disk format ESXi will
    accept, and needs no conversion of the data itself.
    """
    sectors = size_bytes // 512
    cylinders = max(1, sectors // (255 * 63))
    return VMDK_DESCRIPTOR.format(
        sectors=sectors,
        flat_name=flat_name,
        cylinders=cylinders,
        content_id="%032x" % (size_bytes & 0xFFFFFFFF),
    )
