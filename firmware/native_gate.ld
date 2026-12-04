/* SPDX-License-Identifier: GPL-3.0-only */
ENTRY(_start)
SECTIONS {
    . = 0x02081000;
    .text : { *(.text.entry) *(.text*) *(.rodata*) . = ALIGN(4); gate_info = .; }
    .early_bss 0x01c16800 (NOLOAD) : { *(.bss*) *(.sbss*) }
    ASSERT(SIZEOF(.early_bss) <= 4, "unexpected resident gate globals")
    /DISCARD/ : { *(.comment) *(.note*) }
}
