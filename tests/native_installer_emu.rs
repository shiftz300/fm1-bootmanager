// SPDX-License-Identifier: GPL-3.0-only
// Execute the same native installer in SRAM with the Kura UDP transport modeled
// at its datagram boundary. Stop at the committed physical NOR image.
fn main() {
    let argv: Vec<_> = std::env::args().collect();
    let image = fs::read(&argv[1]).unwrap();
    let seed = fs::read(&argv[2]).unwrap();
    let expected = fs::read(&argv[3]).unwrap();
    let reject = argv[6] == "reject";
    let interrupt = argv[6] == "interrupt";
    let endpoint: SocketAddrV4 = argv[4].parse().unwrap();
    let socket = UdpSocket::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    socket.connect(endpoint).unwrap();
    socket.set_nonblocking(true).unwrap();
    let entry = 0x01c30000;
    let mut machine = fm1_emu_hardware::boot_manager(&seed, entry);
    machine.cpu.regs[0] = 60;
    for (i, &b) in image.iter().enumerate() { machine.soc.ram.write8(entry-RAM_BASE+i as u32, b); }
    let mut emu = Emulator {machine, socket:Some(socket), mailbox:u32::from_str_radix(&argv[5],16).unwrap()-RAM_BASE,
        loader:entry..entry+image.len() as u32,shared:false,in_ram:false,requests:0,audio_peak:0,audio:Vec::new()};
    let initial = emu.machine.soc.flash.revision;
    for _ in 0..180 { emu.advance(10).unwrap(); }
    assert!(emu.requests >= 3, "missing catalog exchange; pc {:x}",emu.machine.cpu.pc);
    for t in [1,300] {
        emu.schedule(t, Action::Key {id:3,down:true});
        emu.schedule(t+100, Action::Key {id:3,down:false});
    }
    let mut invalidated = false;
    for _ in 0..9000 {
        emu.advance(10).unwrap();
        let chip = &emu.machine.soc.flash.mem;
        if chip[0x4000..0x5000].iter().all(|x| *x == 255) { invalidated=true; }
        if interrupt && emu.machine.soc.flash.revision-initial > 5 {
            // Drop power before the new application directory can be committed.
            assert!(chip[0x4000..0x5000].iter().all(|b| *b == 255));
            assert_eq!(&chip[..0x4000],&seed[..0x4000]);
            assert_eq!(&chip[0xff000..],&seed[0xff000..]);
            println!("power cut with boot and key sectors intact");
            return;
        }
        if chip == &expected && !reject && !interrupt {break;}
        if reject && emu.machine.soc.periph.ms() > 45000 {break;}
    }
    if reject {
        assert_eq!(initial,emu.machine.soc.flash.revision,"mutated before authentication");
        assert!(emu.machine.soc.flash.mem == seed);
    } else {
        assert!(invalidated, "first sector was never invalidated");
        assert!(emu.machine.soc.flash.mem == expected,"did not commit; {} requests, pc {:x}, revision {}",
                emu.requests,emu.machine.cpu.pc,emu.machine.soc.flash.revision-initial);
    }
    println!("{}: {} Kura requests, {} NOR mutations",argv[6],emu.requests,emu.machine.soc.flash.revision-initial);
}
