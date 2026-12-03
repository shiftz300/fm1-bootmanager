/* SPDX-License-Identifier: GPL-3.0-only */
/* All live state, including stacks and DHCP DMA, is below NB_LOAD_MIN.
 * XIP holds code and constants. The target can take every low page after handoff. */
MEMORY {
    XIP     (rx) : ORIGIN = @NB_XIP_START@, LENGTH = @NB_XIP_SIZE@
    RAMTEXT (rx) : ORIGIN = 0x01C00000, LENGTH = 0x1000
    RAM     (rw) : ORIGIN = 0x01C01000, LENGTH = 0x5000
    POOL    (rw) : ORIGIN = 0x01C08000, LENGTH = 0x2000
    DMA     (rw) : ORIGIN = 0x01C0A000, LENGTH = 0x1000
    NOINIT  (rw) : ORIGIN = 0x01C0B000, LENGTH = 0x100
}
SECTIONS {
    .text : { KEEP(*(.text.crt0)) *(.text*) *(.rodata*) . = ALIGN(4); _etext = .; } > XIP
    .ram_text : { _rt_start = .; *(.ram_text*) . = ALIGN(4); } > RAMTEXT AT > XIP
    _rt_load = LOADADDR(.ram_text);
    .c1_text : { _c1_start = .; *(.c1_text*) . = ALIGN(4); _c1_end = .; } > RAMTEXT AT > XIP
    _c1_load = LOADADDR(.c1_text);
    _rt_end = _c1_end;
    .data : { . = ALIGN(4); _data_start = .; *(.data*) *(.sdata*) . = ALIGN(4); _data_end = .; } > RAM AT > XIP
    _data_load = LOADADDR(.data);
    .bss (NOLOAD) : { _bss_start = .; *(.bss*) *(.sbss*) *(COMMON) . = ALIGN(4); _bss_end = .; } > RAM
    .pool (NOLOAD) : { _pool_start = .; *(.pool*) . = ALIGN(4); _pool_end = .; } > POOL
    .nb_dma (NOLOAD) : { KEEP(*(.nb_dma)) } > DMA
    .noinit (NOLOAD) : { *(.noinit*) } > NOINIT
    _guard0 = 0x01C0B100; _ustack_lo = 0x01C0B200; _ustack_top = 0x01C0E300;
    _guard1 = 0x01C0E300; _sstack_lo = 0x01C0E400; _sstack_top = @NB_LOAD_MIN@;
    ASSERT(ORIGIN(DMA) + LENGTH(DMA) <= 0x01C20000, "Wi-Fi DMA must stay below 128 KiB")
    ASSERT(_sstack_top - _sstack_lo >= 0xC00, "Supervisor stack overlaps the image")
    /DISCARD/ : { *(.comment) *(.note*) }
}
