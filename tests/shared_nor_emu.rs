// SPDX-License-Identifier: GPL-3.0-only
// Compiled alongside the native emulator for shared_nor_test.py.
fn drumlab_pads(emu: &mut Emulator, stock: bool) {
    for _ in 0..650 { emu.advance(10).unwrap(); }
    if stock {
        // The untouched release uses HOME to close its first-use manual.
        emu.schedule(1, Action::Key { id: 8, down: true });
        emu.schedule(90, Action::Key { id: 8, down: false });
        for _ in 0..170 { emu.advance(10).unwrap(); }
    }
    let screen=&emu.machine.soc.lcd.fb;
    if let Ok(path)=std::env::var("DRUMLAB_FRAME") {
        let raw:Vec<u8>=screen.iter().flat_map(|p|p.to_le_bytes()).collect();
        fs::write(path,raw).unwrap();
    }
    let colors: std::collections::HashSet<_>=screen.iter().collect();
    assert!(colors.len() >= 5, "flat display after startup");
    assert!(screen.iter().filter(|&&p| p >> 11 > 12 && p & 0x7ff < 32).count() < screen.len()/2,
            "red fault screen");
    // The first three white keys (F, G, A) trigger individual Drumlab pads.
    for id in [14,16,18] {
        for _ in 0..150 { emu.advance(10).unwrap(); }
        emu.audio_peak=0;
        emu.advance(100).unwrap();
        let idle=emu.audio_peak;
        emu.audio_peak=0;
        emu.schedule(1,Action::Key {id,down:true});
        emu.schedule(120,Action::Key {id,down:false});
        for _ in 0..35 { emu.advance(10).unwrap(); }
        assert!(emu.audio_peak > idle.saturating_add(100), "pad {id}: idle {idle}, peak {}",emu.audio_peak);
        println!("pad {id}: idle {idle}, peak {}",emu.audio_peak);
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let mut emu = Emulator::open(Path::new(&args[1]), u32::from_str_radix(&args[2], 16).unwrap(),
                                 &args[3], false).unwrap();
    if args[4] != "-" {
        let saved = fs::read(&args[4]).unwrap();
        assert_eq!(saved.len(), FLASH_SIZE);
        emu.machine.soc.restore_flash(&saved);
    }
    let mode = &args[6];
    let offline = mode.starts_with("offline");
    if mode == "drumlab-stock" {
        emu.machine=fm1_emu_hardware::boot_package(&fs::read(&args[7]).unwrap()).unwrap();
        emu.socket=None;
        drumlab_pads(&mut emu,true);
        return;
    }
    let startup_keys: &[u8] = match mode.as_str() {
        "offline-home" => &[8],
        "offline-edit" => &[6],
        _ if !offline && mode != "network-auto" && args[4] != "-" => &[8, 6],
        _ => &[],
    };
    for &id in startup_keys {
        emu.schedule(1, Action::Key { id, down: true });
        emu.schedule(750, Action::Key { id, down: false });
    }
    let revision = emu.machine.soc.flash.revision;
    for _ in 0..180 { emu.advance(10).unwrap(); }
    if offline {
        assert_eq!(emu.requests, 0);
    } else {
        assert!(emu.requests >= 3, "directory or remembered image was not requested");
    }
    if !offline && mode != "network-auto" {
        emu.schedule(10, Action::Key { id: 3, down: true });
        emu.schedule(110, Action::Key { id: 3, down: false });
    }
    let mut jumped = false;
    for _ in 0..4000 {
        emu.advance(10).unwrap();
        let pc = emu.machine.cpu.pc;
        // A small diagnostic may finish its RAM entry stub between two polling points.
        let xip_marker = emu.machine.soc.ram.read32(0xf100) == 0x4e4f5232;
        let running = if mode.ends_with("probe") { xip_marker && (0x02010000..0x02011000).contains(&pc) } else { emu.in_ram };
        if running {
            jumped = true;
            break;
        }
        if (mode == "reject" || mode == "offline-damaged") && emu.machine.soc.periph.ms() > 9000 { break; }
    }
    assert_eq!(jumped, mode != "reject" && mode != "offline-damaged", "entry state, requests {}", emu.requests);
    let writes = emu.machine.soc.flash.revision - revision;
    fs::write(&args[5], &emu.machine.soc.flash.mem).unwrap();
    if args.get(7).is_some() && ["ram","offline"].contains(&mode.as_str()) {
        drumlab_pads(&mut emu,false);
    } else if ["cold", "warm", "ram", "offline", "network-auto"].contains(&mode.as_str()) {
        for _ in 0..550 { emu.advance(10).unwrap(); }
        for id in 14..22 { emu.schedule(1, Action::Key { id, down: true }); }
        for _ in 0..90 { emu.advance(10).unwrap(); }
        if emu.audio_peak == 0 {
            // Drumlab opens its guide on first use; HOME returns to the pads.
            for id in 14..22 { emu.schedule(1, Action::Key { id, down: false }); }
            emu.schedule(20, Action::Key { id: 8, down: true });
            emu.schedule(1120, Action::Key { id: 8, down: false });
            for _ in 0..140 { emu.advance(10).unwrap(); }
            for id in 14..22 { emu.schedule(1, Action::Key { id, down: true }); }
            for _ in 0..100 { emu.advance(10).unwrap(); }
        }
        assert!(emu.audio_peak > 100, "audio peak {}", emu.audio_peak);
    }
    if offline { assert_eq!(emu.requests, 0); }
    if offline || mode == "network-auto" || mode == "warm" || mode == "reject" { assert_eq!(writes, 0); } else { assert!(writes > 0); }
    println!("{mode}: {} requests, {writes} flash mutations before handoff, audio peak {}", emu.requests, emu.audio_peak);
}
