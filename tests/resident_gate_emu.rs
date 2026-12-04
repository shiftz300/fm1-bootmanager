// SPDX-License-Identifier: GPL-3.0-only
mod fm1_emu_hardware;
use fm1_soc::Action;
use std::fs;
fn main() {
    let argv: Vec<_> = std::env::args().collect();
    let mut machine = fm1_emu_hardware::boot_package(&fs::read(&argv[1]).unwrap()).unwrap();
    // The upstream package emulator uses app.bin's start by default.
    // The SPL instead uses the CPU entry from app_area_head.
    machine.cpu.pc = 0x02081000;
    let stage = fs::read(&argv[2]).unwrap();
    let flash = machine.soc.flash.mem.clone();
    let mode = &argv[3];
    let original_r0 = machine.cpu.regs[0];
    let original_sp = machine.cpu.sp;
    let keys: &[u8] = match mode.as_str() {
        "combo" => &[6, 8],
        "home" => &[8],
        "edit" => &[6],
        _ => &[],
    };
    let panel = &mut machine.soc.periph;
    for (time, down) in [(1, true), (220, false)] {
        for &id in keys {
            panel
                .script
                .push_back((panel.cycle_of_ms(time), Action::Key { id, down }));
        }
    }
    let expected = if mode == "combo" {
        0x01c30000
    } else {
        0x02000120
    };
    while machine.cpu.pc != expected {
        assert!(machine.soc.periph.ms() < 1000, "pc {:x}", machine.cpu.pc);
        // Single-step close to the handoff to check r0 and SP before guest startup.
        machine
            .run(if machine.soc.periph.ms() > 120 {
                1
            } else {
                250
            })
            .unwrap();
    }
    assert!(machine.soc.flash.mem == flash);
    assert_eq!(machine.cpu.sp, original_sp);
    if mode == "combo" {
        assert_eq!(machine.cpu.regs[0], 60);
        let leds = machine.soc.periph.led_peek();
        assert!(leds[6] > 0.0 && leds[8] > 0.0);
        for (i, &byte) in stage.iter().enumerate() {
            assert_eq!(machine.soc.ram.read8(0x30000 + i as u32), byte);
        }
    } else {
        assert_eq!(machine.cpu.regs[0], original_r0);
    }
    let handoff = machine.soc.periph.ms();
    if mode == "normal" {
        let panel = &mut machine.soc.periph;
        let press = panel.ms() + 8000;
        for (at, id, down) in [
            (press, 8, true),
            (press + 90, 8, false),
            (press + 1800, 12, true),
            (press + 1890, 12, false),
        ] {
            panel
                .script
                .push_back((panel.cycle_of_ms(at), Action::Key { id, down }));
        }
        for (offset, b) in [0x99, 36, 120, 0x89, 36, 0].into_iter().enumerate() {
            let at = press + 400 + (offset / 3) as u64 * 200 + (offset % 3) as u64;
            panel
                .script
                .push_back((panel.cycle_of_ms(at), Action::Midi { b }));
        }
        for (at, down) in [(press + 620, true), (press + 1620, false)] {
            for id in (14..38).step_by(4) {
                panel
                    .script
                    .push_back((panel.cycle_of_ms(at), Action::Key { id, down }));
            }
        }
        panel.script.make_contiguous().sort_by_key(|(at, _)| *at);
        let mut peak = 0;
        while machine.soc.periph.ms() < press + 2700 {
            machine.run(30_000).unwrap();
            for sample in machine.soc.periph.audio.drain(..) {
                peak = peak.max(sample.unsigned_abs());
            }
        }
        assert!(peak > 100, "cold-started firmware did not produce audio");
    }
    println!("{} {mode}: handoff at {} ms", argv[1], handoff);
}
