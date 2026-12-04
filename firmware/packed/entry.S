/* SPDX-License-Identifier: GPL-3.0-only */
.section .text.entry,"ax"
.globl _start
_start:
    goto 1f
    rts
1:  /* Decoder stack grows below the Wi-Fi stage's load address. */
    r0 = sp
    sp = 0x01c20000
    [--sp] = {r0}
    [--sp] = {rets}
    call boot_sloop
    /* Corrupt input returns to the SPL on the original stack. */
    {rets} = [sp++]
    {r0} = [sp++]
    sp = r0
    rts
