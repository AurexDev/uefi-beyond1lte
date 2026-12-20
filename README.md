# Mu-Silicium firmware for the Samsung Galaxy S10 (beyond1lte)

Mu-Silicium firmware builder for the Samsung Galaxy S10 with additional patches.

## Requirements
- Linux host
- Bash 4.0+
- Git
- Python 3.10+
- GNU Make

## Building
```bash
./build.sh
```

## What works
- Internal Storage
- Linux Boot (7.2.0-rc-2)
- Display
- Buttons

## What does not work
- ACPI (disabled, no implementation yet)
- SD Card
- USB

## Notes
- The device tree blob used is based on the DTS source files from https://github.com/tannerbruhn/u-boot
- Linux only boots with KASLR off, if enabled the boot will reboot on "smp: Initializing secondary CPUs"

## License
- Most of the Mu-Silicium project is licensed under BSD-2-Clause, except the GPL drivers which are licensed under GPL-2.0-or-later
- This project is licensed under GPL-2.0-only
