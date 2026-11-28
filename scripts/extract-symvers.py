#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Extract exact Module.symvers from an official Talos kernel image and cross-verify against its .ko modules."""

from __future__ import annotations

import argparse
from pathlib import Path
import struct
import subprocess
import sys

DECOMPRESSORS = (
    (b"\x28\xb5\x2f\xfd", ["zstd", "-d", "-c"]),
    (b"\x1f\x8b\x08", ["gzip", "-d", "-c"]),
    (b"\xfd7zXZ\x00", ["xz", "-d", "-c"]),
)

REQUIRED_SYMS = (
    "__start___ksymtab",
    "__stop___ksymtab",
    "__start___ksymtab_gpl",
    "__stop___ksymtab_gpl",
    "__start___kcrctab",
    "__stop___kcrctab",
    "__start___kcrctab_gpl",
    "__stop___kcrctab_gpl",
)


def extract_vmlinux(vmlinuz_bytes: bytes) -> bytes:
    if vmlinuz_bytes[:4] == b"\x7fELF":
        return vmlinuz_bytes

    for magic, cmd in DECOMPRESSORS:
        pos = 0
        while True:
            off = vmlinuz_bytes.find(magic, pos)
            if off == -1:
                break
            proc = subprocess.run(cmd, input=vmlinuz_bytes[off:], capture_output=True)
            if proc.stdout[:4] == b"\x7fELF":
                return proc.stdout
            pos = off + 1

    raise RuntimeError("Failed to locate compressed vmlinux ELF inside vmlinuz")


def parse_pt_load(elf: bytes) -> list[tuple[int, int, int]]:
    if elf[:4] != b"\x7fELF" or elf[4] != 2 or elf[5] != 1:
        raise RuntimeError("Unsupported vmlinux ELF format (expected 64-bit little-endian ELF)")
    (e_phoff,) = struct.unpack_from("<Q", elf, 32)
    e_phentsize, e_phnum = struct.unpack_from("<HH", elf, 54)
    segments: list[tuple[int, int, int]] = []
    for i in range(e_phnum):
        p_type, _flags, p_offset, p_vaddr, _paddr, p_filesz, _memsz, _align = struct.unpack_from(
            "<IIQQQQQQ", elf, e_phoff + i * e_phentsize
        )
        if p_type == 1 and p_filesz > 0:  # PT_LOAD
            segments.append((p_vaddr, p_vaddr + p_filesz, p_offset))
    return segments


def parse_system_map(path: Path) -> dict[str, int]:
    bounds: dict[str, int] = {}
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.split()
            if len(parts) == 3 and parts[2] in REQUIRED_SYMS:
                bounds[parts[2]] = int(parts[0], 16)
    missing = [s for s in REQUIRED_SYMS if s not in bounds]
    if missing:
        raise RuntimeError(f"System.map is missing required symbols: {', '.join(missing)}")
    return bounds


def parse_ko_versions(ko_bytes: bytes) -> list[tuple[str, int]]:
    (e_shoff,) = struct.unpack_from("<Q", ko_bytes, 40)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", ko_bytes, 58)
    (shstr_off,) = struct.unpack_from("<Q", ko_bytes, e_shoff + e_shstrndx * e_shentsize + 24)
    versions: list[tuple[str, int]] = []
    for i in range(e_shnum):
        sh = e_shoff + i * e_shentsize
        sh_name, _type, _flags, _addr, sh_offset, sh_size = struct.unpack_from("<IIQQQQ", ko_bytes, sh)
        end = ko_bytes.index(b"\x00", shstr_off + sh_name)
        name = ko_bytes[shstr_off + sh_name : end].decode("ascii", "replace")
        if name == "__versions":
            for off in range(sh_offset, sh_offset + sh_size, 64):
                (crc,) = struct.unpack_from("<Q", ko_bytes, off)
                sym = ko_bytes[off + 8 : off + 64].split(b"\x00", 1)[0].decode("ascii")
                versions.append((sym, crc))
    return versions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel-dir", type=Path, required=True, help="Root of ghcr.io/siderolabs/kernel")
    parser.add_argument("--output", type=Path, required=True, help="Output Module.symvers path")
    parser.add_argument("--verify-modules", type=int, default=15, help="Number of stock .ko modules to cross-check")
    args = parser.parse_args()

    sysmap_path = args.kernel_dir / "boot" / "System.map"
    vmlinuz_path = args.kernel_dir / "boot" / "vmlinuz"
    modules_root = args.kernel_dir / "usr" / "lib" / "modules"

    bounds = parse_system_map(sysmap_path)
    vmlinux = extract_vmlinux(vmlinuz_path.read_bytes())
    segments = parse_pt_load(vmlinux)

    def v2f(vaddr: int) -> int:
        for start, end, offset in segments:
            if start <= vaddr < end:
                return offset + (vaddr - start)
        raise RuntimeError(f"Virtual address {hex(vaddr)} not mapped in PT_LOAD")

    def read_cstr(vaddr: int) -> str:
        foff = v2f(vaddr)
        end = vmlinux.index(b"\x00", foff)
        return vmlinux[foff:end].decode("ascii")

    symvers: dict[str, tuple[int, str, str]] = {}
    tables = (
        ("__start___ksymtab", "__stop___ksymtab", "__start___kcrctab", "__stop___kcrctab", "EXPORT_SYMBOL"),
        (
            "__start___ksymtab_gpl",
            "__stop___ksymtab_gpl",
            "__start___kcrctab_gpl",
            "__stop___kcrctab_gpl",
            "EXPORT_SYMBOL_GPL",
        ),
    )

    lines: list[str] = []
    for ks_s, ks_e, kc_s, kc_e, export_type in tables:
        ks_start, ks_end = bounds[ks_s], bounds[ks_e]
        kc_start, kc_end = bounds[kc_s], bounds[kc_e]
        if (ks_end - ks_start) % 12 != 0 or (kc_end - kc_start) % 4 != 0:
            raise RuntimeError(f"Unexpected table alignment for {ks_s}/{kc_s}")
        count = (ks_end - ks_start) // 12
        crc_count = (kc_end - kc_start) // 4
        if count != crc_count:
            raise RuntimeError(f"Table count mismatch for {ks_s}: {count} vs {crc_count}")

        for i in range(count):
            entry_vaddr = ks_start + i * 12
            _val_off, name_off, ns_off = struct.unpack_from("<iii", vmlinux, v2f(entry_vaddr))
            name = read_cstr(entry_vaddr + 4 + name_off)
            ns = read_cstr(entry_vaddr + 8 + ns_off) if ns_off != 0 else ""
            (crc,) = struct.unpack_from("<I", vmlinux, v2f(kc_start + i * 4))
            symvers[name] = (crc, export_type, ns)
            if ns:
                lines.append(f"0x{crc:08x}\t{name}\tvmlinux\t{export_type}\t{ns}\n")
            else:
                lines.append(f"0x{crc:08x}\t{name}\tvmlinux\t{export_type}\n")

    if "module_layout" not in symvers:
        raise RuntimeError("Extracted symvers is missing module_layout")

    # Cross-verify against stock .ko modules shipped in the same Talos kernel image.
    ko_files = sorted(modules_root.rglob("*.ko"))[: args.verify_modules]
    if not ko_files:
        raise RuntimeError(f"No reference .ko files found under {modules_root}")

    checked = 0
    for ko_path in ko_files:
        for sym, crc in parse_ko_versions(ko_path.read_bytes()):
            if sym in symvers:
                expected_crc = symvers[sym][0]
                if crc != expected_crc:
                    raise RuntimeError(
                        f"CRC mismatch for {sym} in {ko_path}: ko=0x{crc:08x} != extracted=0x{expected_crc:08x}"
                    )
                checked += 1

    if checked == 0:
        raise RuntimeError("Cross-verification checked 0 symbols")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("".join(lines), encoding="utf-8")
    print(
        f"Extracted {len(symvers)} symbols to {args.output} "
        f"(cross-verified {checked} symbol CRCs across {len(ko_files)} official Talos modules: 0 mismatches)"
    )


if __name__ == "__main__":
    main()
