// SPDX-License-Identifier: GPL-3.0-only
mod fm1_emu_hardware;

use fm1_soc::machine::Machine;
use fm1_soc::{FLASH_SIZE, RAM_BASE, XIP_BASE, XIP_FLASH_OFFSET};
use fm1_soc::periph::Action;
use std::ffi::{c_char, CStr};
use std::fs;
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4, UdpSocket};
use std::ops::Range;
use std::path::Path;

const LOAD: u32 = 0x01c0_f000;
const RAM_END: u32 = 0x01c7_fd50;
const ENTRY: u32 = 0x0200_0120;
const XIP_END: u32 = 0x0200_c000;
// Matches the opt-in image composed by tools/sloop3_boot.py.
const SLOOP3_AREA_BYTES: usize = 474_838;
const SLOOP3_LOADER: Range<u32> = 0x0202_a000..0x0203_4000;
const PACKET_BYTES: usize = 48 + 32 + 1024 + 16;

pub struct Emulator {
    machine: Machine,
    socket: Option<UdpSocket>,
    mailbox: u32,
    loader: Range<u32>,
    shared: bool,
    in_ram: bool,
    requests: u32,
    audio_peak: u16,
    audio: Vec<i16>,
}

impl Emulator {
    fn open(path: &Path, address: u32, endpoint: &str, sloop3: bool) -> io::Result<Self> {
        const MAX_IMAGE: usize = (XIP_END - XIP_BASE) as usize;
        const MAILBOX_BYTES: u32 = 8 + 2 * PACKET_BYTES as u32;
        let image = fs::read(path)?;
        let shared = !sloop3 && image.get(16..29) == Some(b"app_area_head") &&
            image.get(48..55) == Some(b"app.bin");
        let (valid_image, loader) = if shared {
            ((0x121..=0x10000).contains(&image.len()), ENTRY..XIP_BASE + 0x10000)
        } else if sloop3 {
            (image.len() == SLOOP3_AREA_BYTES, SLOOP3_LOADER)
        } else {
            (((ENTRY - XIP_BASE) as usize + 1..=MAX_IMAGE).contains(&image.len()), ENTRY..XIP_END)
        };
        if !valid_image
            || !(RAM_BASE..=LOAD - MAILBOX_BYTES).contains(&address)
            || address % 4 != 0
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "Invalid emulator launcher",
            ));
        }
        let mut flash = vec![0xff; FLASH_SIZE];
        flash[XIP_FLASH_OFFSET..XIP_FLASH_OFFSET + image.len()].copy_from_slice(&image);
        let machine = if shared { fm1_emu_hardware::boot_shared(&image, ENTRY) }
                      else { fm1_emu_hardware::boot_manager(&flash, ENTRY) };
        let endpoint: SocketAddrV4 = endpoint
            .parse()
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, e))?;
        let local = if endpoint.ip().is_loopback() {
            Ipv4Addr::LOCALHOST
        } else {
            Ipv4Addr::UNSPECIFIED
        };
        let socket = UdpSocket::bind((local, 0))?;
        socket.connect(endpoint)?;
        socket.set_nonblocking(true)?;
        Ok(Self {
            machine,
            socket: Some(socket),
            mailbox: address - RAM_BASE,
            loader,
            shared,
            in_ram: false,
            requests: 0,
            audio_peak: 0,
            audio: Vec::with_capacity(8192),
        })
    }

    fn exchange(&mut self) {
        let Some(socket) = &self.socket else { return };
        let pc = self.machine.cpu.pc;
        if self.loader.contains(&pc) {
            self.in_ram = false;
        } else if (LOAD..RAM_END).contains(&pc) || (self.shared && (0x0201_0000..0x0207_4000).contains(&pc)) {
            self.in_ram = true;
        } else if pc == ENTRY {
            self.in_ram = false;
        }
        if self.in_ram {
            return;
        }

        let ram = &mut self.machine.soc.ram;
        let mut packet = [0; PACKET_BYTES];
        let tx = ram.read32(self.mailbox) as usize;
        if tx != 0 && tx <= packet.len() {
            for (i, byte) in packet[..tx].iter_mut().enumerate() {
                *byte = ram.read8(self.mailbox + 8 + i as u32);
            }
            if socket.send(&packet[..tx]).is_ok() {
                self.requests += 1;
            }
            ram.write32(self.mailbox, 0);
        }
        if ram.read32(self.mailbox + 4) == 0 {
            if let Ok(n) = socket.recv(&mut packet) {
                for (i, &byte) in packet[..n].iter().enumerate() {
                    ram.write8(self.mailbox + 8 + PACKET_BYTES as u32 + i as u32, byte);
                }
                ram.write32(self.mailbox + 4, n as u32);
            }
        }
    }

    fn advance(&mut self, ms: u32) -> Result<(), String> {
        let end = self.machine.soc.periph.ms() + u64::from(ms);
        while self.machine.soc.periph.ms() < end {
            self.machine.run(30_000)?;
            self.exchange();
        }
        let samples = &mut self.machine.soc.periph.audio;
        if self.audio.len() + samples.len() > 8192 {
            self.audio.clear();
        }
        for sample in samples.drain(..) {
            self.audio_peak = self.audio_peak.max(sample.unsigned_abs());
            self.audio.push(sample);
        }
        Ok(())
    }

    fn schedule(&mut self, delay_ms: u64, action: Action) {
        let periph = &mut self.machine.soc.periph;
        let at = periph.cycle_of_ms(periph.ms() + delay_ms);
        let position = periph
            .script
            .iter()
            .position(|(cycle, _)| *cycle > at)
            .unwrap_or(periph.script.len());
        periph.script.insert(position, (at, action));
    }
}

// Mailbox payload is a digest from a catalog page verified by the guest.
#[no_mangle]
pub unsafe extern "C" fn fm1_take_package(emu: *mut Emulator, digest: *mut u8) -> bool {
    let emu = &mut *emu;
    if emu.socket.is_none() || emu.in_ram || digest.is_null() {
        return false;
    }
    let ram = &mut emu.machine.soc.ram;
    if ram.read32(emu.mailbox) != 0x4657_5343 {
        return false;
    }
    for (i, byte) in std::slice::from_raw_parts_mut(digest, 32).iter_mut().enumerate() {
        *byte = ram.read8(emu.mailbox + 8 + i as u32);
    }
    ram.write32(emu.mailbox, 0);
    true
}

#[no_mangle]
pub unsafe extern "C" fn fm1_open_package(path: *const c_char) -> *mut Emulator {
    let Ok(path) = CStr::from_ptr(path).to_str() else {
        return std::ptr::null_mut();
    };
    let result = fs::read(path).and_then(|bytes| {
        fm1_emu_hardware::boot_package(&bytes).map_err(|error| io::Error::new(io::ErrorKind::InvalidData, error))
    });
    match result {
        Ok(machine) => Box::into_raw(Box::new(Emulator {
            machine,
            socket: None,
            mailbox: 0,
            loader: 0..0,
            shared: false,
            in_ram: false,
            requests: 0,
            audio_peak: 0,
            audio: Vec::with_capacity(8192),
        })),
        Err(error) => {
            eprintln!("open firmware package: {error}");
            std::ptr::null_mut()
        }
    }
}

// The AppKit front end owns the handle and runs these functions on its main thread.
#[no_mangle]
pub unsafe extern "C" fn fm1_open(
    path: *const c_char,
    address: u32,
    endpoint: *const c_char,
    sloop3: bool,
) -> *mut Emulator {
    let Ok(path) = CStr::from_ptr(path).to_str() else {
        return std::ptr::null_mut();
    };
    let Ok(endpoint) = CStr::from_ptr(endpoint).to_str() else {
        return std::ptr::null_mut();
    };
    match Emulator::open(Path::new(path), address, endpoint, sloop3) {
        Ok(emu) => Box::into_raw(Box::new(emu)),
        Err(e) => {
            eprintln!("open emulator: {e}");
            std::ptr::null_mut()
        }
    }
}

#[no_mangle]
pub unsafe extern "C" fn fm1_close(emu: *mut Emulator) {
    drop(Box::from_raw(emu));
}

#[no_mangle]
pub unsafe extern "C" fn fm1_advance(emu: *mut Emulator, ms: u32, rgba: *mut u8) -> i32 {
    let emu = &mut *emu;
    if let Err(error) = emu.advance(ms) {
        eprintln!("emulator halted: {error}");
        return -1;
    }
    if !rgba.is_null() {
        let fb = &emu.machine.soc.lcd.fb;
        let out = std::slice::from_raw_parts_mut(rgba, fb.len() * 4);
        for (dst, &pixel) in out.chunks_exact_mut(4).zip(fb) {
            let r = (pixel >> 11) as u8;
            let g = (pixel >> 5 & 63) as u8;
            let b = (pixel & 31) as u8;
            dst.copy_from_slice(&[r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2, 255]);
        }
    }
    i32::from(emu.in_ram)
}

#[no_mangle]
pub unsafe extern "C" fn fm1_turn(emu: *mut Emulator, encoder: u8, clicks: i32) {
    (&mut *emu).schedule(
        1,
        Action::Enc {
            enc: encoder,
            clicks,
        },
    );
}

#[no_mangle]
pub unsafe extern "C" fn fm1_press(emu: *mut Emulator, id: u8) {
    let emu = &mut *emu;
    emu.schedule(1, Action::Key { id, down: true });
    let release = if id == 8 && emu.in_ram { 1100 } else { 90 };
    emu.schedule(release, Action::Key { id, down: false });
}

#[no_mangle]
pub unsafe extern "C" fn fm1_requests(emu: *const Emulator) -> u32 {
    (*emu).requests
}

#[no_mangle]
pub unsafe extern "C" fn fm1_read_flash(emu: *const Emulator, offset: usize, output: *mut u8, length: usize) -> bool {
    let Some(end) = offset.checked_add(length) else { return false };
    let Some(bytes) = (&*emu).machine.soc.flash.mem.get(offset..end) else { return false };
    if output.is_null() { return false }
    std::ptr::copy_nonoverlapping(bytes.as_ptr(), output, length);
    true
}

#[no_mangle]
pub unsafe extern "C" fn fm1_audio_peak(emu: *const Emulator) -> u16 {
    (*emu).audio_peak
}

#[no_mangle]
pub unsafe extern "C" fn fm1_key(emu: *mut Emulator, note: u8, down: bool) {
    if note < 27 {
        (&mut *emu).schedule(
            1,
            Action::Key {
                id: 14 + note,
                down,
            },
        );
    }
}

#[no_mangle]
pub unsafe extern "C" fn fm1_midi(emu: *mut Emulator, status: u8, first: u8, second: u8) {
    let emu = &mut *emu;
    for (index, b) in [status, first, second].into_iter().enumerate() {
        emu.schedule(index as u64 + 1, Action::Midi { b });
    }
}

#[no_mangle]
pub unsafe extern "C" fn fm1_audio(emu: *mut Emulator, dst: *mut i16, max: usize) -> usize {
    let emu = &mut *emu;
    let count = emu.audio.len().min(max) & !1;
    std::ptr::copy_nonoverlapping(emu.audio.as_ptr(), dst, count);
    emu.audio.drain(..count);
    count
}

#[no_mangle]
pub unsafe extern "C" fn fm1_notes_down(emu: *const Emulator) -> u32 {
    let emu = &*emu;
    emu.machine.soc.periph.keys_down[14..]
        .iter()
        .enumerate()
        .fold(0, |bits, (i, &down)| bits | (u32::from(down) << i))
}
