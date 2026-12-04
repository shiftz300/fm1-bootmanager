// SPDX-License-Identifier: GPL-3.0-only
mod fm1_emu_hardware;
use fm1_soc::Action;
use std::fs;
fn main() {
    let args: Vec<_> = std::env::args().collect();
    let mut machine = fm1_emu_hardware::boot_shared(&fs::read(&args[1]).unwrap(), 0x02000120);
    let guest = fs::read(&args[2]).unwrap();
    let mode = args.get(4).map(String::as_str).unwrap_or("normal");
    let base = if mode == "combo" {
        0x01c20000
    } else {
        0x01c30000
    };
    let keys: &[u8] = match mode {
        "combo" => &[6, 8],
        "home" => &[8],
        "edit" => &[6],
        _ => &[],
    };
    let panel = &mut machine.soc.periph;
    for &id in keys {
        panel
            .script
            .push_back((panel.cycle_of_ms(1), Action::Key { id, down: true }));
    }
    for &id in keys {
        panel
            .script
            .push_back((panel.cycle_of_ms(220), Action::Key { id, down: false }));
    }
    // The test's bare SPL model supplies boot parameters but starts with an
    // unset SP. The compact entry must be able to bootstrap its own stack.
    const RETURN_SENTINEL: u32 = 0x01c18000;
    machine.cpu.rets = RETURN_SENTINEL;
    let initial = machine.soc.flash.mem.clone();
    while !(base..base + guest.len() as u32).contains(&machine.cpu.pc) {
        // The caller's zeroed SRAM landing pad contains NOPs. A run quantum
        // can cross the return instruction before the test observes the PC.
        if (RETURN_SENTINEL..RETURN_SENTINEL + 0x1000).contains(&machine.cpu.pc) {
            assert_eq!(mode, "reject", "unexpected return to the bootloader");
            assert!(initial == machine.soc.flash.mem);
            println!("Damaged stream returned without running guest or writing NOR");
            return;
        }
        machine.run(250).unwrap();
        assert!(
            machine.soc.periph.ms() < 10000,
            "timeout {:x}",
            machine.cpu.pc
        );
    }
    assert_ne!(mode, "reject", "handed off a damaged image");
    assert!(initial == machine.soc.flash.mem, "boot wrote to NOR");
    for (i, b) in guest.iter().enumerate() {
        assert_eq!(
            machine.soc.ram.read8(base - 0x01c00000 + i as u32),
            *b,
            "RAM at {i}"
        );
    }
    println!(
        "{} guest handoff at {} emulated ms, {} identical RAM bytes",
        args[1],
        machine.soc.periph.ms(),
        guest.len()
    );
    if mode == "combo" {
        let leds = machine.soc.periph.led_peek();
        assert!(leds[6] > 0.0 && leds[8] > 0.0);
        let saved = machine.soc.ram.read32(0x7f28);
        let xip = if (0x020291c8..0x02045400).contains(&saved) {
            saved
        } else {
            machine.cpu.regs[0]
        };
        assert!((0x020291c8..0x02045400).contains(&xip));
        println!("HOME + EDIT selected Wi-Fi loader; both LEDs lit; pairing pointer {xip:08x}");
        return;
    }
    let p = &mut machine.soc.periph;
    let at = p.ms() + 5000;
    p.script
        .push_back((p.cycle_of_ms(at), Action::Key { id: 14, down: true }));
    p.script.push_back((
        p.cycle_of_ms(at + 400),
        Action::Key {
            id: 14,
            down: false,
        },
    ));
    let mut peak = 0;
    while machine.soc.periph.ms() < at + 900 {
        machine.run(30000).unwrap();
        for sample in machine.soc.periph.audio.drain(..) {
            peak = peak.max(sample.unsigned_abs());
        }
    }
    assert!(peak > 100);
    fs::write(&args[3], &machine.soc.flash.mem[0x78000..]).unwrap();
    println!("audio peak {peak}; zero writes before handoff");
}
