#!/usr/bin/env bash

# SPDX-License-Identifier: GPL-2.0-only
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
FIRMWARE="$ROOT/firmware"
WORK_DIR="${WORK_DIR:-$ROOT/work}"
if [[ -n "${MU_DIR:-}" ]]; then
  MU_DIR_IS_EXTERNAL=1
else
  MU_DIR="$WORK_DIR/Mu-Silicium"
  MU_DIR_IS_EXTERNAL=0
fi
OUT_DIR="$ROOT/out"
TARGET="RELEASE"
DO_CLEAN=0
HOST_PKG_MANAGER=""
FV_DIR=""
FV_DIR_SET=0

usage() {
  cat <<'USAGE'
Standalone Galaxy S10 (beyond1lte) UEFI builder

Usage:
  ./build.sh [options]

Options:
  --clean                 Remove work/ and the selected output directory first.
  --debug                 Build a DEBUG firmware image.
  --release               Build a RELEASE image (default).
  --setup-host PKG_MGR    Run Mu's setup_env.sh with a package manager (e.g. apt).
  --fv-dir DIR    Include additional files from DIR in the firmware volume.
  --output DIR            Output directory (default: ./out).
  --help                  Show this help.
USAGE
}

while (($#)); do
  case "$1" in
    --clean) DO_CLEAN=1; shift ;;
    --debug) TARGET="DEBUG"; shift ;;
    --release) TARGET="RELEASE"; shift ;;
    --setup-host)
      [[ $# -ge 2 ]] || { echo "--setup-host requires a package manager name" >&2; exit 2; }
      HOST_PKG_MANAGER="$2"; shift 2 ;;
    --fv-dir)
      [[ $# -ge 2 ]] || { echo "--fv-dir requires a directory" >&2; exit 2; }
      FV_DIR="$2"; FV_DIR_SET=1; shift 2 ;;
    --output)
      [[ $# -ge 2 ]] || { echo "--output requires a directory" >&2; exit 2; }
      OUT_DIR="$2"; shift 2 ;;
    --help|-h) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if ((FV_DIR_SET)) && [[ -z "$FV_DIR" ]]; then
  echo "--fv-dir requires a non-empty directory path" >&2
  exit 2
fi
if ((FV_DIR_SET)) && [[ ! -d "$FV_DIR" ]]; then
  echo "--fv-dir directory does not exist or is not a directory: $FV_DIR" >&2
  exit 2
fi

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Missing required command: $1" >&2
    exit 1
  }
}

require_cmd git
require_cmd python3
require_cmd make

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "This pinned Mu-Silicium build flow is intended for Linux hosts." >&2
  echo "Use a Linux distribution or WSL2 rather than native macOS for this builder." >&2
  exit 1
fi

if ((DO_CLEAN)); then
  rm -rf "$WORK_DIR" "$OUT_DIR"
fi
mkdir -p "$WORK_DIR" "$OUT_DIR"

read_kv() {
  local file="$1" key="$2"
  awk -F= -v key="$key" '$1 == key {gsub(/["[:space:]]/, "", $2); print $2; exit}' "$file"
}
MU_URL="$(read_kv "$FIRMWARE/mu/UPSTREAM" GIT_URL)"
MU_COMMIT="$(read_kv "$FIRMWARE/mu/UPSTREAM" GIT_COMMIT)"
BASECORE_COMMIT="$(read_kv "$FIRMWARE/mu-basecore/UPSTREAM" GIT_COMMIT)"
[[ -n "$MU_URL" && -n "$MU_COMMIT" && -n "$BASECORE_COMMIT" ]] || {
  echo "Could not read pinned upstream revisions from firmware/*/UPSTREAM." >&2
  exit 1
}

if ! git -C "$MU_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  if [[ -e "$MU_DIR" ]]; then
    echo "MU_DIR exists but is not a git checkout: $MU_DIR" >&2
    exit 1
  fi
  echo "Cloning Mu-Silicium at pinned revision $MU_COMMIT ..."
  mkdir -p "$(dirname "$MU_DIR")"
  git clone "$MU_URL" "$MU_DIR"
fi

if (( ! MU_DIR_IS_EXTERNAL )); then
  echo "Resetting builder-managed Mu-Silicium workspace to a clean upstream state ..."
  git -C "$MU_DIR" submodule foreach --recursive 'git reset --hard && git clean -fd'
  git -C "$MU_DIR" reset --hard
  git -C "$MU_DIR" clean -fd
else
  echo "Using external MU_DIR; preserving its existing working-tree changes."
fi

echo "Checking out pinned Mu-Silicium revision ..."
git -C "$MU_DIR" fetch --tags origin "$MU_COMMIT"
git -C "$MU_DIR" checkout --detach "$MU_COMMIT"
git -C "$MU_DIR" submodule sync --recursive

if (( ! MU_DIR_IS_EXTERNAL )); then
  git -C "$MU_DIR" submodule deinit -f -- Silicium-ACPI >/dev/null 2>&1 || true
fi
git -C "$MU_DIR" submodule update --init --recursive -- \
  Binaries \
  Common/Mu \
  Common/Mu_OEM_Sample \
  Mu_Basecore \
  Silicon/Silicium/OpensslPkg/Library/OpensslLib/openssl

if [[ ! -d "$MU_DIR/Mu_Basecore/.git" && ! -f "$MU_DIR/.gitmodules" ]]; then
  echo "Mu_Basecore submodule was not initialized." >&2
  exit 1
fi
ACTUAL_BASECORE="$(git -C "$MU_DIR/Mu_Basecore" rev-parse HEAD 2>/dev/null || true)"
if [[ "$ACTUAL_BASECORE" != "$BASECORE_COMMIT" ]]; then
  echo "Mu_Basecore revision mismatch: expected $BASECORE_COMMIT, got ${ACTUAL_BASECORE:-missing}." >&2
  exit 1
fi

if [[ -n "$HOST_PKG_MANAGER" ]]; then
  if [[ ! -x "$MU_DIR/setup_env.sh" ]]; then
    echo "Mu-Silicium setup_env.sh not found; cannot install host dependencies." >&2
    exit 1
  fi
  echo "Installing host dependencies using package manager: $HOST_PKG_MANAGER ..."
  (cd "$MU_DIR" && ./setup_env.sh -p "$HOST_PKG_MANAGER")
fi

apply_patch_once() {
  local repo="$1" patch="$2"
  local patch_name
  patch_name="$(basename "$patch")"

  if git -C "$repo" apply --reverse --check "$patch" >/dev/null 2>&1; then
    echo "Patch already applied: $patch_name"
    return 0
  fi

  if git -C "$repo" apply --check "$patch"; then
    echo "Applying $patch_name ..."
    git -C "$repo" apply "$patch"
    return 0
  fi

  echo "Patch does not apply cleanly: $patch" >&2
  echo "Repository: $repo" >&2
  echo "HEAD: $(git -C "$repo" rev-parse HEAD 2>/dev/null || echo unknown)" >&2
  echo "Working-tree changes (if any):" >&2
  git -C "$repo" status --short >&2 || true
  echo "Git's patch diagnostics:" >&2
  git -C "$repo" apply --check --verbose "$patch" >&2 || true
  echo "No patch was applied. Inspect the first reported file/hunk before changing pins or forcing the patch." >&2
  exit 1
}

apply_patch_once "$MU_DIR" "$FIRMWARE/mu/patches/platform.patch"
apply_patch_once "$MU_DIR" "$FIRMWARE/mu/patches/silicon.patch"
apply_patch_once "$MU_DIR/Mu_Basecore" "$FIRMWARE/mu-basecore/patches/mu-basecore.patch"

PREPARE_ARGS=(
  --mu "$MU_DIR"
  --dtb "$FIRMWARE/beyond1lte.dtb"
  --firmware-source "$FIRMWARE"
)
if ((FV_DIR_SET)); then
  PREPARE_ARGS+=(--fv-dir "$FV_DIR")
fi
python3 "$ROOT/scripts/prepare_mu.py" "${PREPARE_ARGS[@]}"

EXTRA_MU_PATCHES="$ROOT/firmware/mu/patches/extra"

if [[ -d "$EXTRA_MU_PATCHES" ]]; then
    shopt -s nullglob
    for patch in "$EXTRA_MU_PATCHES"/*.patch; do
        apply_patch_once "$MU_DIR" "$patch"
    done
    shopt -u nullglob
fi

VENV="$WORK_DIR/.venv"
if [[ ! -x "$VENV/bin/python" ]]; then
  python3 -m venv "$VENV"
fi
# shellcheck disable=SC1091
source "$VENV/bin/activate"
python -m pip install --upgrade pip
if [[ -f "$MU_DIR/pip-requirements.txt" ]]; then
  python -m pip install -r "$MU_DIR/pip-requirements.txt"
fi

DEVICE_BUILD="$MU_DIR/Platforms/Samsung/beyond1ltePkg/DeviceBuild.py"
if [[ ! -f "$DEVICE_BUILD" ]]; then
  echo "DeviceBuild.py not found: $DEVICE_BUILD" >&2
  exit 1
fi

echo "Running Mu-Silicium platform setup ..."
python "$DEVICE_BUILD" --setup

echo "Updating Mu-Silicium workspace metadata ..."
python "$DEVICE_BUILD" --update

MU_ORCHESTRATOR="$MU_DIR/build_uefi.py"
if [[ ! -f "$MU_ORCHESTRATOR" ]]; then
  echo "Mu-Silicium build orchestrator not found: $MU_ORCHESTRATOR" >&2
  exit 1
fi

echo "Building beyond1lte firmware and Android boot image through Mu's native pipeline ($TARGET / AARCH64) ..."
(
  cd "$MU_DIR"
  python "$MU_ORCHESTRATOR" --device beyond1lte --release "$TARGET"
)

NATIVE_BOOT_IMAGE="$MU_DIR/Mu-beyond1lte.img"
if [[ ! -s "$NATIVE_BOOT_IMAGE" ]]; then
  echo "Mu's build_uefi.py did not produce the expected image: $NATIVE_BOOT_IMAGE" >&2
  exit 1
fi
if [[ "$(head -c 8 "$NATIVE_BOOT_IMAGE")" != "ANDROID!" ]]; then
  echo "Mu produced an output file without Android boot-image magic: $NATIVE_BOOT_IMAGE" >&2
  exit 1
fi
cp "$NATIVE_BOOT_IMAGE" "$OUT_DIR/Mu-beyond1lte.img"

cp "$FIRMWARE/beyond1lte.dtb" "$OUT_DIR/beyond1lte.dtb"

BUILD_DIR="$MU_DIR/Build"
if [[ ! -d "$BUILD_DIR" ]]; then
  echo "Mu build directory was not produced: $BUILD_DIR" >&2
  exit 1
fi

shopt -s nullglob
fd_files=("$BUILD_DIR"/*/*/FV/*.fd "$BUILD_DIR"/*/*/FV/*.FD)
if ((${#fd_files[@]} == 0)); then
  mapfile -d '' fd_files < <(find "$BUILD_DIR" -type f \( -iname '*.fd' \) -print0)
fi
if ((${#fd_files[@]} == 0)); then
  echo "No firmware .fd image found under $BUILD_DIR" >&2
  exit 1
fi
for fd in "${fd_files[@]}"; do
  cp "$fd" "$OUT_DIR/$(basename "$fd")"
done

{
  echo "Target: beyond1lte (Samsung Galaxy S10 / SM-G973F)"
  echo "Mu-Silicium: $MU_COMMIT"
  echo "Mu_Basecore: $BASECORE_COMMIT"
  echo "Build type: $TARGET"
  echo "DTB: beyond1lte.dtb (provided u-boot.dtb)"
  echo "Boot manager: Mu built-in"
  echo "FVApplication: built-in dummy UEFI application (FV-resident)"
  if ((FV_DIR_SET)); then
    echo "External FV directory: $FV_DIR (supplied for RAW freeform embedding)"
  else
    echo "External FV directory: none"
  fi
  echo "Android image packaging: Mu build_uefi.py (native pipeline)"
  echo "Built: $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  echo
  sha256sum "$OUT_DIR"/*.fd "$OUT_DIR"/*.efi "$OUT_DIR"/*.dtb "$OUT_DIR"/*.img 2>/dev/null || true
} > "$OUT_DIR/build-info.txt"

echo "Build artifacts copied to: $OUT_DIR"
