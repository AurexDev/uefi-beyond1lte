/**
  Samsung Galaxy S10 (Exynos 9820) reset-system implementation.

  The bundled S10 U-Boot code treats PSCI as unavailable when PSCI_VERSION
  returns 0xffffffff, so this board implementation does not assume PSCI
  SYSTEM_OFF is usable. The board DT describes the PMU syscon registers used
  by Linux: PS_HOLD_CONTROL at +0x030c (clear bit 8 to power off), and SWRESET
  at +0x3a00 (set bit 1 to reboot).

  The PMU is marked EFI_MEMORY_RUNTIME and its pointer is converted when the
  OS installs the virtual address map, so this implementation remains usable
  from the UEFI ResetSystem runtime service after ExitBootServices().

  SPDX-License-Identifier: BSD-2-Clause-Patent
**/

#include <PiDxe.h>

#include <Guid/EventGroup.h>
#include <IndustryStandard/ArmStdSmc.h>

#include <Library/ArmMonitorLib.h>
#include <Library/BaseLib.h>
#include <Library/DebugLib.h>
#include <Library/DxeServicesTableLib.h>
#include <Library/IoLib.h>
#include <Library/ResetSystemLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiRuntimeLib.h>

#define S10_PMU_BASE                 0x15860000ULL
#define S10_PMU_LENGTH               0x00010000ULL
#define S10_PMU_PS_HOLD_CONTROL      0x030C
#define S10_PMU_PS_HOLD_ENABLE       (1U << 8)
#define S10_PMU_SWRESET              0x3A00
#define S10_PMU_SWRESET_REQUEST      (1U << 1)

STATIC volatile UINT8  *mPmuBase = (volatile UINT8 *)(UINTN)S10_PMU_BASE;
STATIC BOOLEAN         mPmuRuntimeReady = FALSE;

/**
  Convert the PMU pointer after the OS has installed the virtual address map.
**/
STATIC
VOID
EFIAPI
S10PmuVirtualAddressChange (
  IN EFI_EVENT  Event,
  IN VOID       *Context
  )
{
  EFI_STATUS  Status;

  Status = EfiConvertPointer (0, (VOID **)&mPmuBase);
  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_ERROR, "S10 ResetSystem: PMU pointer conversion failed: %r\n", Status));
    mPmuBase           = NULL;
    mPmuRuntimeReady   = FALSE;
  }
}

/**
  Register the PMU MMIO range as runtime memory.

  This is deliberately deferred until EndOfDxe: ResetSystemRuntimeDxe is
  dispatched from the early DXE APRIORI list, before the board's later DXE
  drivers have necessarily installed all GCD resources. EndOfDxe occurs after
  DXE dispatch, before BDS invokes Mu's built-in boot manager.
**/
STATIC
EFI_STATUS
S10RegisterPmuRuntimeRange (
  VOID
  )
{
  EFI_STATUS                       Status;
  EFI_GCD_MEMORY_SPACE_DESCRIPTOR  Descriptor;
  EFI_PHYSICAL_ADDRESS             DescriptorEnd;

  Status = gDS->GetMemorySpaceDescriptor (S10_PMU_BASE, &Descriptor);
  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_ERROR, "S10 ResetSystem: PMU GCD descriptor unavailable: %r\n", Status));
    return Status;
  }

  if ((Descriptor.GcdMemoryType != EfiGcdMemoryTypeMemoryMappedIo) ||
      (Descriptor.Length > MAX_UINT64 - Descriptor.BaseAddress))
  {
    DEBUG ((DEBUG_ERROR, "S10 ResetSystem: PMU is not a valid GCD MMIO range\n"));
    return EFI_UNSUPPORTED;
  }

  DescriptorEnd = Descriptor.BaseAddress + Descriptor.Length;
  if ((Descriptor.BaseAddress > S10_PMU_BASE) ||
      (DescriptorEnd < (S10_PMU_BASE + S10_PMU_LENGTH)))
  {
    DEBUG ((DEBUG_ERROR, "S10 ResetSystem: PMU GCD descriptor does not cover 64 KiB\n"));
    return EFI_UNSUPPORTED;
  }

  if ((Descriptor.Attributes & EFI_MEMORY_RUNTIME) == 0) {
    Status = gDS->SetMemorySpaceAttributes (
                    S10_PMU_BASE,
                    S10_PMU_LENGTH,
                    EFI_MEMORY_RUNTIME
                    );
    if (EFI_ERROR (Status)) {
      DEBUG ((DEBUG_ERROR, "S10 ResetSystem: cannot mark PMU runtime: %r\n", Status));
      return Status;
    }
  }

  mPmuRuntimeReady = TRUE;
  DEBUG ((DEBUG_INFO, "S10 ResetSystem: PMU [0x%lx, 0x%lx) registered for runtime access\n",
          (UINT64)S10_PMU_BASE, (UINT64)(S10_PMU_BASE + S10_PMU_LENGTH)));
  return EFI_SUCCESS;
}

/**
  EndOfDxe notification: all DXE drivers have had an opportunity to publish
  their GCD resources, and this runs before BDS invokes the boot manager
  an EFI boot option.
**/
STATIC
VOID
EFIAPI
S10PmuEndOfDxe (
  IN EFI_EVENT  Event,
  IN VOID       *Context
  )
{
  EFI_STATUS  Status;

  Status = S10RegisterPmuRuntimeRange ();
  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_ERROR, "S10 ResetSystem: PMU runtime registration failed: %r\n", Status));
  }
}

/**
  Constructor: register notifications only. Do not query GCD here because the
  reset runtime driver is dispatched early in this platform's APRIORI list.
**/
RETURN_STATUS
EFIAPI
S10ResetSystemLibConstructor (
  VOID
  )
{
  EFI_STATUS  Status;
  EFI_EVENT   VirtualAddressChangeEvent;
  EFI_EVENT   EndOfDxeEvent;

  Status = gBS->CreateEventEx (
                  EVT_NOTIFY_SIGNAL,
                  TPL_NOTIFY,
                  S10PmuVirtualAddressChange,
                  NULL,
                  &gEfiEventVirtualAddressChangeGuid,
                  &VirtualAddressChangeEvent
                  );
  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_ERROR, "S10 ResetSystem: cannot register VA-change event: %r\n", Status));
    return EFI_SUCCESS;
  }

  Status = gBS->CreateEventEx (
                  EVT_NOTIFY_SIGNAL,
                  TPL_CALLBACK,
                  S10PmuEndOfDxe,
                  NULL,
                  &gEfiEndOfDxeEventGroupGuid,
                  &EndOfDxeEvent
                  );
  if (EFI_ERROR (Status)) {
    DEBUG ((DEBUG_ERROR, "S10 ResetSystem: cannot register EndOfDxe event: %r\n", Status));
    gBS->CloseEvent (VirtualAddressChangeEvent);
    return EFI_SUCCESS;
  }

  return EFI_SUCCESS;
}

/**
  Use PSCI SYSTEM_RESET only as a last-resort reset path. The S10 secure
  monitor may reject it; ResetSystem must not return.
**/
STATIC
VOID
S10PsciFallback (
  IN UINTN  FunctionId
  )
{
  ARM_MONITOR_ARGS  Args = { 0 };

  Args.Arg0 = FunctionId;
  ArmMonitorCall (&Args);
  CpuDeadLoop ();
}

VOID
EFIAPI
ResetCold (
  VOID
  )
{
  if (mPmuRuntimeReady && (mPmuBase != NULL)) {
    MmioWrite32 ((UINTN)(mPmuBase + S10_PMU_SWRESET), S10_PMU_SWRESET_REQUEST);
    CpuDeadLoop ();
  }

  S10PsciFallback (ARM_SMC_ID_PSCI_SYSTEM_RESET);
}

VOID
EFIAPI
ResetWarm (
  VOID
  )
{
  ResetCold ();
}

VOID
EFIAPI
ResetShutdown (
  VOID
  )
{
  if (mPmuRuntimeReady && (mPmuBase != NULL)) {
    // Match the S10 syscon-poweroff DT node: regmap_update_bits(+0x30c, 0x100, 0).
    MmioAnd32 ((UINTN)(mPmuBase + S10_PMU_PS_HOLD_CONTROL), ~S10_PMU_PS_HOLD_ENABLE);
    CpuDeadLoop ();
  }

  // Do not call PSCI SYSTEM_OFF here: the bundled U-Boot code treats an
  // invalid PSCI_VERSION as no usable PSCI interface. A dead loop is safer
  // than an unintended reboot if the PMU runtime mapping is unavailable.
  DEBUG ((DEBUG_ERROR, "S10 ResetSystem: PMU is not runtime-mapped; refusing PSCI SYSTEM_OFF\n"));
  CpuDeadLoop ();
}

VOID
EFIAPI
ResetPlatformSpecific (
  IN UINTN  DataSize,
  IN VOID   *ResetData
  )
{
  (VOID)DataSize;
  (VOID)ResetData;
  ResetCold ();
}

VOID
EFIAPI
ResetSystem (
  IN EFI_RESET_TYPE  ResetType,
  IN EFI_STATUS      ResetStatus,
  IN UINTN           DataSize,
  IN VOID            *ResetData OPTIONAL
  )
{
  (VOID)ResetStatus;

  switch (ResetType) {
    case EfiResetShutdown:
      ResetShutdown ();
      break;

    case EfiResetPlatformSpecific:
      ResetPlatformSpecific (DataSize, ResetData);
      break;

    case EfiResetWarm:
    case EfiResetCold:
    default:
      ResetCold ();
      break;
  }

  // All reset paths above are required to be non-returning.
  CpuDeadLoop ();
}
