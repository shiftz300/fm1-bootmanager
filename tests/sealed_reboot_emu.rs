// SPDX-License-Identifier: GPL-3.0-only
mod fm1_emu_hardware;
use fm1_core::Bus;
use fm1_soc::Action;
use std::fs;

fn main() {
    let args: Vec<_> = std::env::args().collect();
    let package = fs::read(&args[1]).unwrap();
    let mut machine = fm1_emu_hardware::boot_package(&package).unwrap();
    let radio = fs::read(&args[2]).unwrap();
    let hexa = |index: usize| u32::from_str_radix(&args[index], 16).unwrap();
    machine.cpu.pc = hexa(3); // m-bootloader uses app_area_head's CPU entry.
    let original = machine.soc.flash.mem.clone();
    const PORT_A_OUT: u32 = 0x50000;
    const PORT_A_DIR: u32 = 0x50008;
    const MATRIX_ENABLE: u32 = 1 << 2;
    // The ROM may leave PA2 as an input. The emulator still returns key
    // samples in that state, so check the physical prerequisite explicitly.
    let output = machine.soc.read32(PORT_A_OUT);
    let direction = machine.soc.read32(PORT_A_DIR);
    machine.soc.write32(PORT_A_OUT, output | MATRIX_ENABLE);
    machine.soc.write32(PORT_A_DIR, direction | MATRIX_ENABLE);
    let panel = &mut machine.soc.periph;
    for (at, down) in [(1, true), (220, false)] {
        for id in [6, 8] {
            panel
                .script
                .push_back((panel.cycle_of_ms(at), Action::Key { id, down }));
        }
    }
    while machine.cpu.pc != 0x01c20000 {
        assert!(
            machine.soc.periph.ms() < 1000,
            "cold boot did not reach the radio stage"
        );
        let steps = if machine.soc.periph.ms() < 210 {
            250
        } else {
            1
        };
        machine.run(steps).unwrap();
    }
    assert_eq!(machine.soc.read32(PORT_A_OUT) & MATRIX_ENABLE, 0);
    assert_eq!(machine.soc.read32(PORT_A_DIR) & MATRIX_ENABLE, 0);
    assert_eq!(machine.cpu.regs[0], hexa(4));
    for (offset, byte) in radio.into_iter().enumerate() {
        assert_eq!(machine.soc.ram.read8(0x20000 + offset as u32), byte);
    }
    let leds = machine.soc.periph.led_peek();
    assert!(leds[6] > 0.0 && leds[8] > 0.0);
    assert!(original == machine.soc.flash.mem);
    println!(
        "HOME + EDIT resumed the paired Wi-Fi stage at {} ms",
        machine.soc.periph.ms()
    );

    let mut machine = fm1_emu_hardware::boot_package(&package).unwrap();
    machine.cpu.pc = hexa(3);
    while machine.cpu.pc != hexa(5) {
        assert!(
            machine.soc.periph.ms() < 1000,
            "offline cold boot did not reach the firmware entry (PC {:x})",
            machine.cpu.pc,
        );
        let steps = if machine.soc.periph.ms() < 120 {
            250
        } else {
            1
        };
        machine.run(steps).unwrap();
    }
    assert!(original == machine.soc.flash.mem);
    println!(
        "offline cold boot reached the original entry at {} ms",
        machine.soc.periph.ms()
    );
    if args[6] == "drumlab" {
        let panel = &mut machine.soc.periph;
        // The factory guide consumes pad presses until HOME dismisses it.
        for (at, down) in [(8000, true), (8100, false)] {
            panel
                .script
                .push_back((panel.cycle_of_ms(at), Action::Key { id: 8, down }));
        }
        for (offset, b) in [0x99, 36, 120, 0x89, 36, 0].into_iter().enumerate() {
            let at = 8500 + (offset / 3) as u64 * 200 + (offset % 3) as u64;
            panel
                .script
                .push_back((panel.cycle_of_ms(at), Action::Midi { b }));
        }
        for (at, down) in [(8800, true), (9300, false)] {
            for id in [14, 18, 22, 26] {
                panel
                    .script
                    .push_back((panel.cycle_of_ms(at), Action::Key { id, down }));
            }
        }
        let mut peak = 0;
        while machine.soc.periph.ms() < 10_000 {
            machine.run(30_000).unwrap();
            for sample in machine.soc.periph.audio.drain(..) {
                peak = peak.max(sample.unsigned_abs());
            }
        }
        let frame = &machine.soc.lcd.fb;
        assert!(frame.iter().filter(|&&pixel| pixel != 0).count() > 256);
        assert!(peak > 100, "Drumlab did not produce audio");
        println!("Drumlab drew its UI and produced audio (peak {peak})");
    }
}
