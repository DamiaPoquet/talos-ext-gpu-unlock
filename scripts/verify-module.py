#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Verify compiled gpu_unlock.ko against the target Talos kernel's vermagic and Module.symvers."""

from __future__ import annotations

import argparse
from pathlib import Path
import struct
import sys


def parse_elf_sections(ko_bytes: bytes) -> dict[str, bytes]:
    if ko_bytes[:4] != b"\x7fELF" or ko_bytes[4] != 2 or ko_bytes[5] != 1:
        raise RuntimeError("Module is not a 64-bit little-endian ELF object")
    (e_shoff,) = struct.unpack_from("<Q", ko_bytes, 40)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", ko_bytes, 58)
    (shstr_off,) = struct.unpack_from("<Q", ko_bytes, e_shoff + e_shstrndx * e_shentsize + 24)
    sections: dict[str, bytes] = {}
    for i in range(e_shnum):
        sh = e_shoff + i * e_shentsize
        sh_name, _type, _flags, _addr, sh_offset, sh_size = struct.unpack_from("<IIQQQQ", ko_bytes, sh)
        end = ko_bytes.index(b"\x00", shstr_off + sh_name)
        name = ko_bytes[shstr_off + sh_name : end].decode("ascii", "replace")
        sections[name] = ko_bytes[sh_offset : sh_offset + sh_size]
    return sections


def parse_modinfo(section: bytes) -> dict[str, list[str]]:
    info: dict[str, list[str]] = {}
    for entry in section.split(b"\x00"):
        if not entry or b"=" not in entry:
            continue
        key, val = entry.decode("utf-8", "replace").split("=", 1)
        info.setdefault(key, []).append(val)
    return info


def parse_versions(section: bytes) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    for off in range(0, len(section), 64):
        (crc,) = struct.unpack_from("<Q", section, off)
        sym = section[off + 8 : off + 64].split(b"\x00", 1)[0].decode("ascii")
        out.append((sym, crc))
    return out


def load_symvers(path: Path) -> dict[str, int]:
    symvers: dict[str, int] = {}
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            parts = line.strip().split("\t")
            if len(parts) >= 2:
                symvers[parts[1]] = int(parts[0], 16)
    return symvers


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module", type=Path, required=True, help="Path to compiled gpu_unlock.ko")
    parser.add_argument("--symvers", type=Path, required=True, help="Path to extracted Module.symvers")
    parser.add_argument("--kernel-dir", type=Path, required=True, help="Root of ghcr.io/siderolabs/kernel")
    args = parser.parse_args()

    sections = parse_elf_sections(args.module.read_bytes())

    # 1. Ensure no .BTF/.BTF.base section that could fail CONFIG_DEBUG_INFO_BTF_MODULES validation.
    for forbidden in (".BTF", ".BTF.base"):
        if forbidden in sections:
            raise RuntimeError(f"Module {args.module} contains forbidden section {forbidden}")

    # 2. Verify vermagic matches stock Talos modules byte-for-byte.
    modinfo = parse_modinfo(sections[".modinfo"])
    vermagic = modinfo.get("vermagic", [None])[0]
    if not vermagic:
        raise RuntimeError(f"Module {args.module} has no vermagic in .modinfo")

    ref_kos = sorted((args.kernel_dir / "usr" / "lib" / "modules").rglob("*.ko"))
    if not ref_kos:
        raise RuntimeError("No stock Talos .ko modules found for vermagic comparison")
    ref_modinfo = parse_modinfo(parse_elf_sections(ref_kos[0].read_bytes())[".modinfo"])
    ref_vermagic = ref_modinfo.get("vermagic", [None])[0]
    if vermagic != ref_vermagic:
        raise RuntimeError(f"vermagic mismatch: built={vermagic!r} != talos={ref_vermagic!r}")

    # 3. Verify every imported symbol CRC in __versions matches Module.symvers.
    if "__versions" not in sections:
        raise RuntimeError(f"Module {args.module} is missing __versions section (CONFIG_MODVERSIONS)")

    symvers = load_symvers(args.symvers)
    versions = parse_versions(sections["__versions"])
    if not versions:
        raise RuntimeError("Empty __versions section in module")

    missing = []
    mismatches = []
    for sym, crc in versions:
        if sym not in symvers:
            missing.append(sym)
        elif symvers[sym] != crc:
            mismatches.append((sym, crc, symvers[sym]))

    if missing:
        raise RuntimeError(f"Unresolved symbols not in Talos vmlinux symvers: {', '.join(missing)}")
    if mismatches:
        details = ", ".join(f"{s} (got 0x{g:08x}, want 0x{w:08x})" for s, g, w in mismatches)
        raise RuntimeError(f"Symbol CRC mismatches: {details}")

    print(f"Verified {args.module}:")
    print(f"  vermagic : {vermagic}")
    print(f"  version  : {', '.join(modinfo.get('version', ['unknown']))}")
    print(f"  license  : {', '.join(modinfo.get('license', ['unknown']))}")
    print(f"  symbols  : {len(versions)} imported symbols, 100% matched against Talos vmlinux CRCs")
    print("  BTF      : absent (safe with CONFIG_DEBUG_INFO_BTF_MODULES=y)")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
