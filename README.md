# talos-ext-gpu-unlock

Unofficial [Talos Linux](https://www.talos.dev/) system extension packaging the pre-driver Linux kernel module and firmware assets from [Zagitta/gpu-unlock](https://github.com/Zagitta/gpu-unlock) to unlock full FP16 / BF16 / TF32 tensor core rates on supported NVIDIA GeForce RTX GPUs (RTX 20 / 30 / 40 series; `amd64`).

> **Note:** This repository contains **no** proprietary NVIDIA binaries or firmware blobs. All upstream inputs are fetched and extracted at build time following the same pipeline as `Zagitta/gpu-unlock`.

---

## Requirements & Caveats

1. **Architecture:** `linux/amd64` only.
2. **Supported GPUs:** See [Zagitta/gpu-unlock Supported GPUs](https://github.com/Zagitta/gpu-unlock#supported-gpus) (Ampere RTX 30 series is stable; Ada RTX 40 and Turing RTX 20 are experimental; Blackwell RTX 50 is not supported).
3. **Standard UEFI / Legacy boot (no Secure Boot UKI):**
   - Out-of-tree modules built outside Sidero Labs' signing pipeline are unsigned.
   - Starting in Talos v1.12+, Sidero disables `CONFIG_MODULE_SIG_FORCE` in the kernel and instead enforces signatures via the default kernel argument `module.sig_enforce=1`.
   - When building your Talos installer/ISO with `imager`, you **must** pass `--extra-kernel-arg=-module.sig_enforce` to disable signature enforcement so `gpu_unlock.ko` can load.
   - If you run Secure Boot UKI (`lockdown=confidentiality`), the kernel will still reject unsigned modules; use a UEFI pre-driver unlocker instead.
4. **Talos kernel coupling:** Kernel modules are compiled against a specific Talos kernel release (`vermagic` + exact `Module.symvers` CRCs). Always match the extension tag (e.g. `talos-v1.13.8`) to your exact Talos version, and rebuild when upgrading Talos to a new kernel.

---

## How It Works on Talos

- `gpu_unlock.ko` does **not** patch the NVIDIA driver. You continue using Talos's official `siderolabs/nonfree-kmod-nvidia-*` (or `nvidia-open-gpu-kernel-modules-*`) and `siderolabs/nvidia-container-toolkit-*` extensions unmodified.
- Talos's official NVIDIA kernel module extensions blacklist `nvidia*` in `/usr/local/lib/modprobe.d/nvidia.conf`, so `udevd` does not auto-load `nvidia` during early boot.
- Talos's `KernelModuleSpecController` loads modules listed under `machine.kernel.modules` synchronously in lexicographical order by module name. Because `gpu_unlock` sorts before `nvidia`, `gpu_unlock` runs, applies the unlock + FLR, and finishes before `nvidia` binds the GPU.

### How the module is built & verified

The `Dockerfile` builds `gpu_unlock.ko` cleanly without compiling the entire Linux kernel:

1. Uses the exact `ghcr.io/siderolabs/llvm` + `ghcr.io/siderolabs/tools` toolchain pinned by the target Talos release's `siderolabs/pkgs` revision.
2. Prepares the matching upstream Linux source tree with Talos's `config-amd64` and kernel patches (`make LLVM=1 modules_prepare`).
3. Extracts the exact `Module.symvers` CRCs directly from Sidero's published `ghcr.io/siderolabs/kernel` image (`/boot/vmlinuz` + `/boot/System.map`) and cross-verifies them against official `.ko` modules shipped in that same image (`0 mismatches`).
4. Compiles `gpu_unlock.ko` with `LLVM=1`, strips debug symbols and `.BTF` sections (preventing `CONFIG_DEBUG_INFO_BTF_MODULES` mismatches), and verifies byte-for-byte `vermagic` and 100% `__versions` CRC parity before running `siderolabs/extensions-validator`.

---

## Usage

Because Talos Image Factory (`factory.talos.dev`) only supports official extensions from `siderolabs/extensions`, assemble your Talos installer (or ISO/disk image) using `ghcr.io/siderolabs/imager`.

### 1. Build a Talos installer image with `imager`

Include your desired official extensions alongside `ghcr.io/damiapoquet/talos-ext-gpu-unlock:talos-<version>` and pass `--extra-kernel-arg=-module.sig_enforce`:

```sh
TALOS_VERSION=v1.13.8

# Look up the exact official extension image references for your Talos version:
# https://github.com/siderolabs/extensions/releases
docker run --rm -t -v "$PWD/_out:/out" \
  "ghcr.io/siderolabs/imager:${TALOS_VERSION}" installer \
  --arch amd64 \
  --extra-kernel-arg=-module.sig_enforce \
  --system-extension-image ghcr.io/siderolabs/nonfree-kmod-nvidia-production:<tag> \
  --system-extension-image ghcr.io/siderolabs/nvidia-container-toolkit-production:<tag> \
  --system-extension-image "ghcr.io/damiapoquet/talos-ext-gpu-unlock:talos-${TALOS_VERSION}"
```

Push the resulting `_out/installer-amd64.tar` to a registry reachable by your Talos nodes (e.g. with [`crane`](https://github.com/google/go-containerregistry/tree/main/cmd/crane)):

```sh
crane push _out/installer-amd64.tar ghcr.io/<your-user>/talos-installer:${TALOS_VERSION}-gpu-unlock
```

### 2. Configure `machine.kernel.modules` in Talos

Add `gpu_unlock` with its opt-in `targets` parameter to your Talos machine configuration (it does nothing unless `targets` is set):

```yaml
machine:
  kernel:
    modules:
      - name: gpu_unlock
        parameters:
          # Unlock every supported unbound GPU, or pin specific PCI BDFs (e.g. targets=0000:01:00.0):
          - targets=all
      - name: nvidia
      - name: nvidia_uvm
      - name: nvidia_drm
      - name: nvidia_modeset
```

*(Alternatively, you can pass `--extra-kernel-arg=gpu_unlock.targets=all` to `imager`, though setting `parameters` in `machine.kernel.modules` lets you toggle or change targets via `talosctl patch` without rebuilding the image.)*

### 3. Upgrade and verify

Upgrade the node to your custom installer image:

```sh
talosctl upgrade --image ghcr.io/<your-user>/talos-installer:${TALOS_VERSION}-gpu-unlock --preserve
```

After reboot, verify the unlock in kernel logs:

```sh
talosctl dmesg | grep -iE 'gpu_unlock|nvidia'
```

You should see `gpu_unlock: unlocked` logged for your GPU PCI address before the `nvidia` driver initializes.

---

## Building Locally for Any Talos Version

Resolve the exact upstream metadata for your target Talos release and run `docker build`:

```sh
eval "$(python3 scripts/resolve-talos-metadata.py --talos-version v1.13.8)"

docker buildx build \
  --platform linux/amd64 \
  --build-arg TALOS_VERSION="${TALOS_VERSION}" \
  --build-arg TALOS_MIN_VERSION="${TALOS_MIN_VERSION}" \
  --build-arg PKGS_TAG="${PKGS_TAG}" \
  --build-arg PKGS_GIT_REF="${PKGS_GIT_REF}" \
  --build-arg TOOLS_TAG="${TOOLS_TAG}" \
  --build-arg LINUX_VERSION="${LINUX_VERSION}" \
  --build-arg LINUX_MAJOR="${LINUX_MAJOR}" \
  --build-arg LINUX_SHA256="${LINUX_SHA256}" \
  -t "talos-ext-gpu-unlock:talos-${TALOS_VERSION}" \
  .
```

You can also fork this repository and trigger the **Build Talos gpu-unlock extension** GitHub Actions workflow manually (`workflow_dispatch`) for any Talos version and `Zagitta/gpu-unlock` ref.

---

## Licensing & Firmware Provenance

- The build scripts, Dockerfile, and `Zagitta/gpu-unlock` kernel module are licensed under **GPL-2.0-only** ([LICENSE](LICENSE)).
- At build time, firmware files are extracted from the pinned NVIDIA `610.43.03` packages by `Zagitta/gpu-unlock`'s scripts, preserving NVIDIA's license (`NVIDIA-LICENSE`) and `Zagitta/gpu-unlock`'s [firmware/NOTICE.md](https://github.com/Zagitta/gpu-unlock/blob/main/firmware/NOTICE.md) inside `/usr/local/share/licenses/gpu-unlock/` in the built extension image.
- Review the NVIDIA license terms and `Zagitta/gpu-unlock`'s `firmware/NOTICE.md` before redistributing built images.
