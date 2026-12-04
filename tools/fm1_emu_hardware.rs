// SPDX-License-Identifier: GPL-3.0-only
use fm1_soc::machine::{Machine, Options};
use fm1_soc::{Board, Ram, CPU_HZ, FLASH_SIZE};

const MAIN_SRAM_BYTES: usize = 512 * 1024;

fn options() -> Options {
    Options {
        mhz: CPU_HZ / 1_000_000,
        ram_size: MAIN_SRAM_BYTES,
        strict: true,
        lcd_timed: true,
        skip_idle: false,
        ..Options::default()
    }
}

fn limit_auxiliary_banks(machine: &mut Machine) {
    // Hardware probes did not find either of these upstream emulator banks
    // available as ordinary SRAM on the FM-1.
    machine.soc.ovl = Ram::new(0);
    machine.soc.sram2 = Ram::new(0);
}

pub fn boot_manager(flash: &[u8], entry: u32) -> Machine {
    assert_eq!(flash.len(), FLASH_SIZE, "FM-1 requires a 1 MiB SPI NOR image");
    let mut machine = Machine::from_image(Vec::new(), entry, &options());
    limit_auxiliary_banks(&mut machine);
    machine.soc.restore_flash(flash);
    machine
}

/// Model m-bootloader's encrypted XIP and boot object for an independently installed JLFS launcher.
pub fn boot_shared(area: &[u8], entry: u32) -> Machine {
    use fm1_soc::{stock_boot, RAM_BASE, XIP_FLASH_OFFSET};
    const KEY: u16 = 0x2519; // synthetic unit key
    const PARAMS: u32 = 0x01c7_fe08;
    // Each fetch in the writable slot must pass through the SFC model.
    let mut machine = Machine::from_image(vec![0xff; 0x93000 - XIP_FLASH_OFFSET], entry, &options());
    limit_auxiliary_banks(&mut machine);
    let mut flash = vec![0xff; FLASH_SIZE];
    for (i, chunk) in area.chunks(32).enumerate() {
        let mut state = KEY ^ ((i * 8) as u16);
        for (j, byte) in chunk.iter().enumerate() {
            flash[XIP_FLASH_OFFSET + i * 32 + j] = byte ^ state as u8;
            state = (state << 1) ^ if state & 0x8000 != 0 { 0x1021 } else { 0 };
        }
    }
    machine.cpu.regs[0] = stock_boot(&mut machine.soc, &vec![0xff; FLASH_SIZE], PARAMS, Board::Fm1);
    machine.soc.ram.write32(PARAMS - RAM_BASE + 12, 0xf80a0000 | KEY as u32);
    machine.soc.sfc_boot(KEY, 0x93000);
    machine.soc.restore_flash(&flash);
    machine
}

pub fn boot_package(package: &[u8]) -> Result<Machine, String> {
    let mut options = options();
    options.sfc = true;
    let mut machine = Machine::from_package(package, None, &options)?;
    if machine.soc.board != Board::Fm1 || machine.soc.flash.mem.len() != FLASH_SIZE {
        return Err("Update package is not for the FM-1 with 1 MiB NOR".into());
    }
    limit_auxiliary_banks(&mut machine);
    Ok(machine)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn uses_only_fm1_memory_and_timing() {
        let machine = boot_manager(&vec![0xff; FLASH_SIZE], 0x0200_0120);
        assert_eq!(machine.soc.ram.len(), MAIN_SRAM_BYTES);
        assert_eq!(machine.soc.flash.mem.len(), 1024 * 1024);
        assert!(machine.soc.ovl.is_empty() && machine.soc.sram2.is_empty());
        assert_eq!(machine.soc.periph.hz / machine.soc.periph.cycle_ticks, 240_000_000);
        assert!(machine.soc.lcd_timed);
        assert!(!machine.cpu.jit_on);
    }
}
