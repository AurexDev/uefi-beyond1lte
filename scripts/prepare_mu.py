#!/usr/bin/env python3
"""Apply the S10 overlay and configure the FV application and resources."""

from __future__ import annotations

import argparse
import re
import shutil
import struct
import uuid
from pathlib import Path

FV_APPLICATION_INF = "beyond1ltePkg/FVApplication/FVApplication.inf"
FV_APPLICATION_GUID = uuid.UUID("5AE9940D-1B0F-4D1C-B3D7-7CB3671F9C5D")
FV_FILES_NAMESPACE = uuid.UUID("501DEC27-D1B8-4267-B61D-77022702F93F")
FDF_INCLUDE_MARKER = "  !include SamsungPkg/Extra.fdf.inc"
FDF_BLOCK_BEGIN = "  # BEGIN beyond1lte FV application and files"
FDF_BLOCK_END = "  # END beyond1lte FV application and files"


def fail(message: str) -> None:
    raise SystemExit(f"prepare_mu.py: error: {message}")


def merge_overlay(source: Path, destination: Path) -> None:
    if not source.is_dir():
        fail(f"overlay directory is missing: {source}")
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, dirs_exist_ok=True)


def copy_overlay(source: Path, destination: Path) -> None:
    if not source.is_dir():
        fail(f"required directory is missing: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination)


def copy_file(source: Path, destination: Path) -> None:
    if not source.is_file():
        fail(f"required file is missing: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def validate_dtb(path: Path) -> None:
    data = path.read_bytes()
    if len(data) < 40:
        fail("DTB is too short to contain a valid FDT header")
    magic, total_size = struct.unpack_from(">II", data, 0)
    if magic != 0xD00DFEED or total_size > len(data) or total_size < 40:
        fail("DTB header or total-size field is invalid")
    if b"samsung,beyond1lte\0" not in data:
        fail("DTB is not identified as samsung,beyond1lte")
    if b"Samsung Galaxy S10 (SM-G973F)\0" not in data:
        fail("DTB model string does not identify Galaxy S10 / SM-G973F")
    if b"ufs@13d60000" not in data:
        fail("DTB does not contain the Exynos 9820 UFS controller node")


def ensure_line(path: Path, line: str, before: str | None = None) -> None:
    text = path.read_text(encoding="utf-8")
    if line in text:
        return
    if before is not None:
        if before not in text:
            fail(f"insertion point not found in {path}: {before!r}")
        text = text.replace(before, line + "\n" + before, 1)
    else:
        text = text.rstrip() + "\n\n" + line + "\n"
    path.write_text(text, encoding="utf-8")


def ensure_dsc_section_line(path: Path, section: str, line: str) -> None:
    """Insert a DSC entry into the requested top-level section, not at EOF."""
    text = path.read_text(encoding="utf-8")
    if line in text:
        return
    header = re.search(rf"(?m)^\[{re.escape(section)}\][ \t]*$", text)
    if header is None:
        fail(f"DSC section [{section}] is missing in {path}")
    next_header = re.search(r"(?m)^\[[^\r\n\]]+\][ \t]*$", text[header.end():])
    insert_at = header.end() + next_header.start() if next_header else len(text)
    prefix = text[:insert_at].rstrip()
    suffix = text[insert_at:].lstrip("\r\n")
    text = prefix + "\n  " + line.strip() + "\n\n" + suffix
    path.write_text(text, encoding="utf-8")


def remove_xnu_embedding(mu: Path) -> None:
    dsc = mu / "Platforms/Samsung/beyond1ltePkg/beyond1lte.dsc"
    fdf = mu / "Platforms/Samsung/beyond1ltePkg/beyond1lte.fdf"
    for path in (dsc, fdf):
        text = path.read_text(encoding="utf-8")
        text = re.sub(
            r"(?m)^\s*(?:INF\s+)?beyond1ltePkg/B2LXnuEmbedded/B2LXnuEmbedded\.inf\s*\n",
            "",
            text,
        )
        text = re.sub(r"(?m)^\[Components\]\s*\n\s*\Z", "", text)
        path.write_text(text, encoding="utf-8")
    shutil.rmtree(mu / "Platforms/Samsung/beyond1ltePkg/B2LXnuEmbedded", ignore_errors=True)


def clear_optional_app_integrations(mu: Path) -> None:
    board = mu / "Platforms/Samsung/beyond1ltePkg"
    for name in ("ExternalApp", "UserApp"):
        shutil.rmtree(board / "Applications" / name, ignore_errors=True)
    for path in (board / "beyond1lte.dsc", board / "beyond1lte.fdf"):
        lines = path.read_text(encoding="utf-8").splitlines()
        lines = [line for line in lines if not re.search(
            r"Applications/(?:ExternalApp/ExternalApp|UserApp/[^\s]+)\.inf", line)]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def copy_fv_directory(source: Path, destination: Path) -> list[tuple[str, Path]]:
    """Copy a resource tree and return its files with POSIX relative names."""
    if not source.is_dir():
        fail(f"--fv-dir is not an existing directory: {source}")

    source = source.resolve()
    destination = destination.resolve()
    if source == destination or source in destination.parents or destination in source.parents:
        fail("--fv-dir must not overlap the Mu board package or its FVFiles directory")

    if destination.exists() and not destination.is_dir():
        fail(f"FVFiles destination is not a directory: {destination}")
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, dirs_exist_ok=True)

    # Only files from this invocation are put in the FDF. Existing files in
    # the destination are left alone, including files from an earlier run.
    files = []
    for path in sorted(source.rglob("*")):
        if path.is_file():
            relative = path.relative_to(source).as_posix()
            files.append((relative, destination / relative))
    return files


def fv_file_guid(relative_path: str) -> str:
    """Return a stable FFS GUID derived from a resource's relative path."""
    guid = uuid.uuid5(FV_FILES_NAMESPACE, relative_path)
    if guid == FV_APPLICATION_GUID:
        fail(f"FV resource GUID collides with FVApplication: {relative_path}")
    return str(guid).upper()


def fdf_path_is_safe(relative_path: str, allow_spaces: bool = False) -> bool:
    """Return whether a path can be used as an FDF token or UI string."""
    pattern = r"[A-Za-z0-9_./ -]+" if allow_spaces else r"[A-Za-z0-9_./-]+"
    return re.fullmatch(pattern, relative_path) is not None


def update_fdf(fdf: Path, files: list[tuple[str, Path]]) -> None:
    """Add the built-in app and optional RAW resources to the main FV."""
    text = fdf.read_text(encoding="utf-8")

    # NumBlocks=0 makes FVMAIN only as large as its contents. Tie it to the
    # configured FD size so the inner FV gets the same increased capacity as
    # the outer FVMAIN_COMPACT image.
    text, fvmain_size_changes = re.subn(
        r"(?ms)(\[FV\.FvMain\].*?^[ \t]*NumBlocks[ \t]*=[ \t]*)(?:0|\$\(FD_BLOCKS\))([ \t]*(?:#[^\r\n]*)?)$",
        r"\1$(FD_BLOCKS)        # Match FVMAIN capacity to the configured FD size.",
        text,
        count=1,
    )
    if fvmain_size_changes != 1:
        fail(f"could not find FV.FvMain NumBlocks setting in {fdf}")

    # Replace only the block owned by this preparation script. In particular,
    # do not rewrite the upstream FV layout or its other includes.
    block_pattern = re.compile(
        rf"(?ms)^{re.escape(FDF_BLOCK_BEGIN)}[ \t]*\n.*?^{re.escape(FDF_BLOCK_END)}[ \t]*\n{{0,2}}"
    )
    text = block_pattern.sub("", text)
    text = re.sub(
        rf"(?m)^[ \t]*INF[ \t]+{re.escape(FV_APPLICATION_INF)}[ \t]*\n",
        "",
        text,
    )

    blocks = []
    dtb_raw = "SECTION RAW = beyond1ltePkg/FdtBlob/beyond1lte.dtb"
    if dtb_raw not in text:
        blocks.append(
            "  # Device Tree handed to Linux through the standard FDT configuration table.\n"
            "  INF EmbeddedPkg/Drivers/DtPlatformDxe/DtPlatformDxe.inf\n"
            "  FILE FREEFORM = 25462CDA-221F-47DF-AC1D-259CFAA4E326 {\n"
            f"    {dtb_raw}\n"
            '    SECTION UI = "DeviceTreeBlob"\n'
            "  }\n"
        )

    blocks.append(
        "  # Built-in dummy UEFI application; this is a separate FFS entry.\n"
        f"  INF {FV_APPLICATION_INF}\n"
    )

    if files:
        entries = ["  # Additional files supplied with --fv-dir (RAW freeform entries)."]
        alias_dir = fdf.parent / "FVFilesFdf"
        if any(not fdf_path_is_safe(relative) for relative, _ in files):
            if alias_dir.exists() and not alias_dir.is_dir():
                fail(f"FV alias destination is not a directory: {alias_dir}")
            alias_dir.mkdir(parents=True, exist_ok=True)

        for relative, source in files:
            guid = fv_file_guid(relative)
            if fdf_path_is_safe(relative):
                resource_path = f"beyond1ltePkg/FVFiles/{relative}"
                ui_path = f"FVFiles/{relative}"
            else:
                # EDK II file names are whitespace-delimited. Use a stable
                # alias for unusual names while retaining the copied tree.
                alias_name = f"{guid}.bin"
                shutil.copy2(source, alias_dir / alias_name)
                resource_path = f"beyond1ltePkg/FVFilesFdf/{alias_name}"
                if fdf_path_is_safe(relative, allow_spaces=True):
                    ui_path = f"FVFiles/{relative}"
                else:
                    ui_path = f"FVFilesFdf/{alias_name}"
            entries.append(
                f"  FILE FREEFORM = {guid} {{\n"
                f"    SECTION RAW = {resource_path}\n"
                f"    SECTION UI = \"{ui_path}\"\n"
                "  }"
            )
        blocks.append("\n".join(entries) + "\n")

    if FDF_INCLUDE_MARKER not in text:
        fail(f"could not find FDF insertion point in {fdf}")
    block = FDF_BLOCK_BEGIN + "\n" + "\n".join(blocks) + FDF_BLOCK_END + "\n\n"
    text = text.replace(FDF_INCLUDE_MARKER, block + FDF_INCLUDE_MARKER, 1)
    fdf.write_text(text, encoding="utf-8")


def add_fv_content(
    mu: Path,
    dtb_source: Path,
    firmware_root: Path,
    fv_dir: Path | None,
) -> None:
    board = mu / "Platforms/Samsung/beyond1ltePkg"
    copy_file(dtb_source, board / "FdtBlob/beyond1lte.dtb")
    copy_file(dtb_source, mu / "Resources/DTBs/beyond1lte.dtb")

    dsc = board / "beyond1lte.dsc"
    ensure_dsc_section_line(dsc, "LibraryClasses", "MemoryMapLib|beyond1ltePkg/Library/MemoryMapLib/MemoryMapLib.inf")
    ensure_dsc_section_line(dsc, "LibraryClasses", "KeypadDeviceLib|beyond1ltePkg/Library/KeypadDeviceLib/KeypadDeviceLib.inf")
    ensure_dsc_section_line(dsc, "LibraryClasses", "ResetSystemLib|beyond1ltePkg/Library/ResetSystemLib/ResetSystemLib.inf")
    ensure_dsc_section_line(dsc, "Components", "EmbeddedPkg/Drivers/DtPlatformDxe/DtPlatformDxe.inf")
    ensure_dsc_section_line(dsc, "Components", FV_APPLICATION_INF)

    copy_overlay(firmware_root / "FVApplication", board / "FVApplication")

    files: list[tuple[str, Path]] = []
    if fv_dir is not None:
        files = copy_fv_directory(fv_dir, board / "FVFiles")

    update_fdf(board / "beyond1lte.fdf", files)


def disable_acpi(mu: Path) -> None:
    """Remove incomplete ACPI package paths, table hooks, and shell tooling."""
    board = mu / "Platforms/Samsung/beyond1ltePkg"

    # The pinned platform declares three nonexistent/inapplicable ACPI package
    # roots and marks Silicium-ACPI as a required submodule. The build uses the
    # S10 DTB path instead; no ACPI package is required or built.
    device_build = board / "DeviceBuild.py"
    device_text = device_build.read_text(encoding="utf-8")
    device_text = re.sub(
        r'(?m)^\s*"Silicium-ACPI(?:/[^"\r\n]*)?"\s*,?\s*\n',
        "",
        device_text,
    )
    device_text = re.sub(
        r'(?m)^\s*RequiredSubmodule\s*\(\s*"Silicium-ACPI"\s*,\s*True\s*\)\s*,?\s*\n',
        "",
        device_text,
    )
    if "Silicium-ACPI" in device_text:
        fail("ACPI package references remain in DeviceBuild.py; refusing an incomplete package configuration")
    device_build.write_text(device_text, encoding="utf-8")

    # AcpiView is only a diagnostic shell command; do not link it into this
    # ACPI-less firmware profile.
    dsc = board / "beyond1lte.dsc"
    dsc_text = dsc.read_text(encoding="utf-8")
    dsc_text = re.sub(r"(?im)^\s*AcpiViewCommandLib\|[^\r\n]*\n", "", dsc_text)
    dsc_text = re.sub(r"(?im)^\s*NULL\|ShellPkg/Library/UefiShellAcpiViewCommandLib/[^\r\n]*\n", "", dsc_text)
    dsc_text = re.sub(r"(?im)^\s*#\s*acpiview:.*\n", "", dsc_text)
    dsc_text = re.sub(r"(?im)^\s*#\s*Windows denemeden once.*\n", "", dsc_text)
    dsc_text = re.sub(
        r"(?im)^[ \t]*(?:beyond1lte/AcpiTables\.inf|MdeModulePkg/Universal/Acpi/[^\s]+)\s*\n",
        "",
        dsc_text,
    )
    dsc.write_text(dsc_text, encoding="utf-8")

    fdf = board / "beyond1lte.fdf"
    fdf_text = fdf.read_text(encoding="utf-8")
    fdf_text = re.sub(
        r"(?im)^[ \t]*(?:#\s*)?(?:INF\s+)?(?:MdeModulePkg/Universal/Acpi/[^\s]+|RuleOverride\s*=\s*ACPITABLE\s+[^\s]+)\s*\n",
        "",
        fdf_text,
    )
    fdf.write_text(fdf_text, encoding="utf-8")

    # The generic platform boot manager normally invokes UpdateAcpiTables().
    # This board has no implemented ACPI tables, so remove both the call and
    # its library dependency rather than relying on an empty/no-op provider.
    boot_manager = mu / "Silicon/Silicium/SiliciumPkg/Library/BootManagerLib/BootManager.c"
    boot_text = boot_manager.read_text(encoding="utf-8")
    boot_text = re.sub(
        r"(?m)^\s*#include\s+<Library/AcpiTableUpdateLib\.h>\s*\n",
        "",
        boot_text,
    )
    boot_text = re.sub(r"(?m)^\s*//\s*Update ACPI Tables\s*\n", "", boot_text)
    boot_text, _ = re.subn(r"(?m)^\s*UpdateAcpiTables\s*\(\s*\)\s*;\s*\n", "", boot_text)
    boot_manager.write_text(boot_text, encoding="utf-8")

    boot_inf = mu / "Silicon/Silicium/SiliciumPkg/Library/BootManagerLib/BootManagerLib.inf"
    inf_text = boot_inf.read_text(encoding="utf-8")
    inf_text = re.sub(r"(?im)^\s*AcpiTableUpdateLib\s*\n", "", inf_text)
    boot_inf.write_text(inf_text, encoding="utf-8")

    # This file is documentation for unfinished AML output and is not included.
    (board / "Include/ACPI.inc").unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mu", required=True, type=Path)
    parser.add_argument("--dtb", required=True, type=Path)
    parser.add_argument("--firmware-source", required=True, type=Path)
    parser.add_argument("--fv-dir")
    args = parser.parse_args()

    fv_dir = None
    if args.fv_dir is not None:
        if not args.fv_dir:
            fail("--fv-dir requires a non-empty directory path")
        fv_dir = Path(args.fv_dir).resolve()
        if not fv_dir.is_dir():
            fail(f"--fv-dir is not an existing directory: {fv_dir}")

    mu = args.mu.resolve()
    if not (mu / "Platforms/Samsung/beyond1ltePkg").is_dir():
        fail("Mu workspace does not contain Platforms/Samsung/beyond1ltePkg")
    validate_dtb(args.dtb)

    firmware_root = args.firmware_source.resolve()
    merge_overlay(
        firmware_root / "mu/overlay/Platforms/Samsung/beyond1ltePkg",
        mu / "Platforms/Samsung/beyond1ltePkg",
    )
    merge_overlay(
        firmware_root / "mu/overlay/Silicon/Samsung/S5E9820Pkg",
        mu / "Silicon/Samsung/S5E9820Pkg",
    )
    remove_xnu_embedding(mu)
    clear_optional_app_integrations(mu)
    add_fv_content(
        mu,
        args.dtb.resolve(),
        firmware_root,
        fv_dir,
    )

    disable_acpi(mu)
    print("Prepared beyond1lte Mu workspace (Mu boot manager + FVApplication + DTB, ACPI disabled, no XnuLoader embedding).")
    if fv_dir is not None:
        print(f"Additional FV resources supplied from: {fv_dir}")


if __name__ == "__main__":
    main()
