#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Resolve Talos kernel/pkgs/tools build metadata for a given Talos release."""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request


def fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "talos-ext-gpu-unlock/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode("utf-8").strip()


def extract_pkgfile_var(pkgfile: str, name: str) -> str:
    match = re.search(rf"^\s*{re.escape(name)}:\s*\"?([^\s\"#]+)\"?", pkgfile, re.M)
    if not match:
        raise ValueError(f"Could not find {name!r} in siderolabs/pkgs Pkgfile")
    return match.group(1)


def resolve(talos_version: str) -> dict[str, str]:
    if not re.match(r"^v\d+\.\d+\.\d+", talos_version):
        raise ValueError(f"Expected Talos version like v1.13.8, got {talos_version!r}")

    pkgs_tag = fetch_text(
        f"https://raw.githubusercontent.com/siderolabs/talos/{talos_version}/pkg/machinery/gendata/data/pkgs"
    )
    m_sha = re.search(r"-g([0-9a-f]+)$", pkgs_tag)
    pkgs_git_ref = m_sha.group(1) if m_sha else pkgs_tag

    pkgfile = fetch_text(
        f"https://raw.githubusercontent.com/siderolabs/pkgs/{pkgs_git_ref}/Pkgfile"
    )

    tools_tag = extract_pkgfile_var(pkgfile, "TOOLS_REV")
    linux_version = extract_pkgfile_var(pkgfile, "linux_version")
    linux_sha256 = extract_pkgfile_var(pkgfile, "linux_sha256")
    linux_major = linux_version.split(".", 1)[0]

    parts = talos_version.lstrip("v").split(".")
    talos_min_version = f"v{parts[0]}.{parts[1]}.0"

    return {
        "TALOS_VERSION": talos_version,
        "TALOS_MIN_VERSION": talos_min_version,
        "PKGS_TAG": pkgs_tag,
        "PKGS_GIT_REF": pkgs_git_ref,
        "TOOLS_TAG": tools_tag,
        "LINUX_VERSION": linux_version,
        "LINUX_MAJOR": linux_major,
        "LINUX_SHA256": linux_sha256,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--talos-version", required=True, help="Talos release tag, e.g. v1.13.8")
    parser.add_argument("--format", choices=("env", "json"), default="env")
    args = parser.parse_args()

    meta = resolve(args.talos_version)
    if args.format == "json":
        print(json.dumps(meta, indent=2))
    else:
        for key, value in meta.items():
            print(f"{key}={value}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
