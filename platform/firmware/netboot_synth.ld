/* SPDX-License-Identifier: GPL-3.0-only */
/* Initialized image packed from NB_LOAD_MIN. Low SRAM becomes this
 * firmware's RAM code, data and stacks after the network loader exits. */
MEMORY {
    IMAGE   (rx) : ORIGIN = @NB_LOAD_MIN@, LENGTH = @NB_RAM_END@ - @NB_LOAD_MIN@
    RAMTEXT (rx) : ORIGIN = 0x01C00000, LENGTH = 0x1000
    RAM     (rw) : ORIGIN = 0x01C01000, LENGTH = 0x5000
    NOINIT  (rw) : ORIGIN = 0x01C0B000, LENGTH = 0xFC
    PROBE   (rw) : ORIGIN = 0x01C0B0FC, LENGTH = 4
}
SECTIONS {
    .text : { KEEP(*(.text.crt0)) *(.text*) *(.rodata*) KEEP(*(.hb_desc)) . = ALIGN(4); _etext = .; } > IMAGE
    .ram_text : { _rt_start = .; KEEP(*(.ram_text*)) . = ALIGN(4); } > RAMTEXT AT > IMAGE
    _rt_load = LOADADDR(.ram_text);
    .c1_text : { _c1_start = .; KEEP(*(.c1_text*)) . = ALIGN(4); _c1_end = .; } > RAMTEXT AT > IMAGE
    _c1_load = LOADADDR(.c1_text);
    _rt_end = _c1_end;
    .data : { . = ALIGN(4); _data_start = .; *(.data*) *(.sdata*) . = ALIGN(4); _data_end = .; } > RAM AT > IMAGE
    _data_load = LOADADDR(.data);
    .bss (NOLOAD) : {
        _bss_start = .;
        *-netboot_dock_synth.o(.bss* .sbss* COMMON)
        . = ALIGN(4); _bss_end = .;
    } > RAM
    .synth_bss (NOLOAD) : {
        _synth_bss_start = .; *(.bss*) *(.sbss*) *(COMMON) . = ALIGN(4); _synth_bss_end = .;
    } > IMAGE
    .pool (NOLOAD) : { _pool_start = .; *(.pool*) . = ALIGN(4); _pool_end = .; } > IMAGE
    .noinit (NOLOAD) : { *(.noinit*) } > NOINIT
    .nb_probe (NOLOAD) : { KEEP(*(.nb_probe)) } > PROBE
    _guard0 = 0x01C0B100; _ustack_lo = 0x01C0B200; _ustack_top = 0x01C0E300;
    _guard1 = 0x01C0E300; _sstack_lo = 0x01C0E400; _sstack_top = @NB_LOAD_MIN@;
    ASSERT(_sstack_top - _sstack_lo >= 0xC00, "Supervisor stack overlaps the image")
    /DISCARD/ : { *(.comment) *(.note*) }
}
