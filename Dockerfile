# syntax=docker/dockerfile:1.7

ARG PKGS_TAG=v1.13.0-55-gf677246
ARG PKGS_GIT_REF=f677246
ARG TOOLS_TAG=v1.13.0-8-gc2844e6
ARG EXTENSIONS_VALIDATOR_TAG=84cecb0

FROM ghcr.io/siderolabs/kernel:${PKGS_TAG} AS kernel
FROM ghcr.io/siderolabs/llvm:${TOOLS_TAG} AS llvm
FROM ghcr.io/siderolabs/extensions-validator:${EXTENSIONS_VALIDATOR_TAG} AS validator

FROM ghcr.io/siderolabs/tools:${TOOLS_TAG} AS builder

SHELL ["/bin/bash", "-euo", "pipefail", "-c"]

ARG TALOS_VERSION=v1.13.8
ARG TALOS_MIN_VERSION=v1.13.0
ARG PKGS_GIT_REF
ARG LINUX_VERSION=6.18.42
ARG LINUX_MAJOR=6
ARG LINUX_SHA256=35a8ef5e8fb44467e56a42b40c23c4c10a61d1e95ff8d738f285230e8bed63e7
ARG GPU_UNLOCK_REPO=https://github.com/Zagitta/gpu-unlock.git
ARG GPU_UNLOCK_REF=7eb51bccae0a0b7e599e084d971170e9a1e82d0c
ARG EXTENSION_AUTHOR="Community (built from Zagitta/gpu-unlock)"

ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates \
    CURL_CA_BUNDLE=/etc/ssl/certs/ca-certificates \
    GIT_SSL_CAINFO=/etc/ssl/certs/ca-certificates \
    TMPDIR=/tmp \
    LLVM=1 \
    ARCH=x86

COPY --from=llvm / /
COPY --from=kernel / /kernel-rootfs
COPY --from=validator /extensions-validator /usr/local/bin/extensions-validator

WORKDIR /build
COPY scripts/ /build/scripts/
COPY manifest.yaml.tmpl /build/manifest.yaml.tmpl

# 1. Prepare exact Talos Linux kernel build tree (config + patches + modules_prepare)
#    and extract exact Module.symvers directly from ghcr.io/siderolabs/kernel.
RUN mkdir -p /tmp /build/linux /build/pkgs && \
    curl -fsSL "https://cdn.kernel.org/pub/linux/kernel/v${LINUX_MAJOR}.x/linux-${LINUX_VERSION}.tar.xz" -o /build/linux.tar.xz && \
    echo "${LINUX_SHA256}  /build/linux.tar.xz" | sha256sum -c - && \
    tar -xJf /build/linux.tar.xz --strip-components=1 -C /build/linux && \
    rm -f /build/linux.tar.xz && \
    curl -fsSL "https://github.com/siderolabs/pkgs/archive/${PKGS_GIT_REF}.tar.gz" | \
      tar -xz --strip-components=1 -C /build/pkgs && \
    cp /build/pkgs/kernel/build/config-amd64 /build/linux/.config && \
    cd /build/linux && \
    for p in $(find /build/pkgs/kernel/build/patches -maxdepth 1 -type f -name '*.patch' | sort); do \
      echo "Applying patch: $(basename "$p")"; \
      patch -p1 < "$p"; \
    done && \
    make LLVM=1 ARCH=x86 -j"$(nproc)" modules_prepare && \
    python3 /build/scripts/extract-symvers.py \
      --kernel-dir /kernel-rootfs \
      --output /build/linux/Module.symvers

# 2. Fetch Zagitta/gpu-unlock, build firmware assets, compile gpu_unlock.ko,
#    verify exact vermagic + symbol CRCs, and validate the Talos extension layout.
RUN git init /build/gpu-unlock && \
    git -C /build/gpu-unlock remote add origin "${GPU_UNLOCK_REPO}" && \
    git -C /build/gpu-unlock fetch --depth 1 origin "${GPU_UNLOCK_REF}" && \
    git -C /build/gpu-unlock checkout --detach FETCH_HEAD && \
    cd /build/gpu-unlock && \
    make assets INPUTS=/build/cache/inputs ASSETS=/build/cache/assets && \
    make -C /build/linux LLVM=1 ARCH=x86 M=/build/gpu-unlock/kernel/gpu_unlock -j"$(nproc)" modules && \
    llvm-strip --strip-debug /build/gpu-unlock/kernel/gpu_unlock/gpu_unlock.ko && \
    llvm-objcopy --remove-section=.BTF --remove-section=.BTF.base /build/gpu-unlock/kernel/gpu_unlock/gpu_unlock.ko && \
    python3 /build/scripts/verify-module.py \
      --module /build/gpu-unlock/kernel/gpu_unlock/gpu_unlock.ko \
      --symvers /build/linux/Module.symvers \
      --kernel-dir /kernel-rootfs && \
    KERNELRELEASE="$(cat /build/linux/include/config/kernel.release)" && \
    GPU_UNLOCK_VERSION="$(cat /build/gpu-unlock/VERSION)" && \
    EXTENSION_VERSION="${GPU_UNLOCK_VERSION}-${TALOS_VERSION}" && \
    mkdir -p "/out/rootfs/usr/lib/modules/${KERNELRELEASE}/extra" && \
    install -Dm644 /build/gpu-unlock/kernel/gpu_unlock/gpu_unlock.ko \
      "/out/rootfs/usr/lib/modules/${KERNELRELEASE}/extra/gpu_unlock.ko" && \
    make install-firmware \
      DESTDIR=/out/rootfs \
      ASSETS=/build/cache/assets \
      LICENSEDIR=/usr/local/share/licenses && \
    make install-licenses \
      DESTDIR=/out/rootfs \
      LICENSEDIR=/usr/local/share/licenses && \
    export KERNELRELEASE EXTENSION_VERSION EXTENSION_AUTHOR TALOS_VERSION TALOS_MIN_VERSION && \
    python3 -c 'import os, string; tmpl = string.Template(open("/build/manifest.yaml.tmpl").read()); open("/out/manifest.yaml", "w").write(tmpl.substitute(os.environ))' && \
    cat /out/manifest.yaml && \
    /usr/local/bin/extensions-validator validate --rootfs=/out --pkg-name=gpu-unlock

FROM scratch AS extension
COPY --from=builder /out/manifest.yaml /manifest.yaml
COPY --from=builder /out/rootfs /rootfs
