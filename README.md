# Mu-Silicium firmware for the Samsung Galaxy S10 (beyond1lte)

Mu-Silicium firmware builder for the Samsung Galaxy S10 with additional patches.

## Building
```bash
./build.sh
```

## What works
- Internal Storage
- Linux Boot (7.2.0-rc-2, KASLR off, reboot on secondary CPU init with KASLR on)
- Display
- Buttons

## What does not work
- ACPI (disabled, no implementation yet)
- SD Card
- USB

## License
- Most of the Mu-Silicium project is licensed under BSD-2-Clause, except the GPL drivers which are licensed under GPL-2.0-or-later
- This project is licensed under GPL-2.0-only
