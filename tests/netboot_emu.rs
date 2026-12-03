// SPDX-License-Identifier: GPL-3.0-only
// Pace USB replies against the firmware receiver in the fm1-emu machine.
mod fm1_emu_hardware;

use fm1_soc::machine::Machine;
use fm1_soc::periph::Action;
use std::{env, fs};

fn advance(machine: &mut Machine, ms: u64) {
    let done = machine.soc.periph.ms() + ms;
    while machine.soc.periph.ms() < done {
        machine.run(5000).unwrap();
    }
}

fn key(machine: &mut Machine, at_ms: u64, down: bool) {
    let at = machine.soc.periph.cycle_of_ms(at_ms);
    machine
        .soc
        .periph
        .script
        .push_back((at, Action::Key { id: 3, down }));
}

fn screenshot(machine: &Machine, path: &str) {
    let mut ppm = b"P6\n240 240\n255\n".to_vec();
    for &pixel in &machine.soc.lcd.fb {
        ppm.push(((pixel as u32 >> 11) * 255 / 31) as u8);
        ppm.push(((pixel as u32 >> 5 & 63) * 255 / 63) as u8);
        ppm.push(((pixel as u32 & 31) * 255 / 31) as u8);
    }
    fs::write(path, ppm).unwrap();
}

fn main() {
    let args: Vec<_> = env::args().collect();
    let flash = fs::read(&args[1]).unwrap();
    let script = fs::read_to_string(&args[2]).unwrap();
    let image = fs::read(&args[3]).unwrap();
    let catalog = args[6] == "catalog";
    let accept = args[7].starts_with("verified");
    let sends_at = u32::from_str_radix(&args[8], 16)
        .unwrap()
        .saturating_sub(0x01c0_0000);
    let serial_at = u32::from_str_radix(&args[4], 16).unwrap() - 0x01c0_0000;
    let fragments_at = u32::from_str_radix(&args[5], 16).unwrap() - 0x01c0_0000;
    let mut machine = fm1_emu_hardware::boot_manager(&flash, 0x0200_0120);
    machine.soc.usb_plug();
    if !catalog {
        key(&mut machine, 1000, true);
        key(&mut machine, 1090, false);
    }
    advance(&mut machine, 1400);
    let mut previous_serial = 0;
    let mut seen = [false; 40];
    for event in script.split(';') {
        let (command, hex) = event.split_once(':').unwrap();
        if command == "turn" {
            advance(&mut machine, 180);
            assert_eq!(
                machine.soc.ram.read32(0xb0fc),
                0,
                "Catalog booted without SEL"
            );
            if !std::path::Path::new("catalog-menu.ppm").exists() {
                screenshot(&machine, "catalog-menu.ppm");
            }
            let at = machine.soc.periph.cycles + 1;
            let clicks = hex.parse().unwrap();
            machine
                .soc
                .periph
                .script
                .push_back((at, Action::Enc { enc: 0, clicks }));
            advance(&mut machine, 450);
            continue;
        }
        if command == "expect" {
            assert_eq!(
                machine.soc.ram.read32(sends_at),
                hex.parse::<u32>().unwrap(),
                "Unexpected number of distinct Kura requests while scrolling"
            );
            continue;
        }
        if command == "select" {
            advance(&mut machine, 220);
            screenshot(&machine, "catalog-selection.ppm");
            let now = machine.soc.periph.ms();
            key(&mut machine, now + 10, true);
            key(&mut machine, now + 110, false);
            advance(&mut machine, 250);
            continue;
        }
        let msg: Vec<_> = hex
            .as_bytes()
            .chunks_exact(2)
            .map(|b| u8::from_str_radix(std::str::from_utf8(b).unwrap(), 16).unwrap())
            .collect();
        let serial = msg[2] as u16 | (msg[3] as u16) << 7;
        let fragment = msg[4] as usize;
        if serial != previous_serial {
            seen.fill(false);
            previous_serial = serial;
            if serial == 3 && !catalog {
                advance(&mut machine, 180);
            }
        }
        if seen[fragment] {
            continue;
        }
        seen[fragment] = true;
        let mut ack = false;
        for _ in 0..12 {
            machine.soc.usb.midi_send(&msg);
            advance(&mut machine, 3);
            let ram = &machine.soc.ram;
            let arrived =
                ram.read16(serial_at) == serial && ram.read8(fragments_at + fragment as u32) == 1;
            let jumped = (0x01c0_f000..0x01c7_fd50).contains(&machine.cpu.pc);
            if arrived || jumped || ram.read32(0xb0fc) == 0x4b52_4231 {
                ack = true;
                break;
            }
        }
        assert!(
            ack,
            "Timed out at Kura response {serial}, fragment {fragment}"
        );
    }
    advance(&mut machine, 1500);
    let entered = machine.soc.ram.read32(0xb0fc) == 0x4b52_4231;
    assert_eq!(entered, accept, "Unexpected app_main status");
    if catalog {
        screenshot(&machine, "catalog-final.ppm");
    }
    let payload = image.get(64..).unwrap_or_default();
    if image.is_empty() {
        for at in 0xf000..0xf080 {
            assert_eq!(
                machine.soc.ram.read8(at),
                0,
                "Invalid catalog or manifest wrote SRAM"
            );
        }
    }
    for (offset, byte) in payload.iter().enumerate() {
        assert_eq!(
            machine.soc.ram.read8(0xf000 + offset as u32),
            *byte,
            "SRAM mismatch at {offset:#x}"
        );
    }
    assert_eq!(machine.soc.flash.mem, flash, "NOR changed");
    let peak = machine
        .soc
        .periph
        .audio
        .iter()
        .copied()
        .map(i16::unsigned_abs)
        .max()
        .unwrap_or(0);
    assert_eq!(peak > 100, accept, "Unexpected audio peak {peak}");
    println!(
        "{}: {} RAM payload bytes, audio {peak}, NOR unchanged",
        args[7],
        payload.len()
    );
}
