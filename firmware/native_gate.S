/* SPDX-License-Identifier: GPL-3.0-only */
.section .text.entry,"ax",@progbits
.globl _start
_start:
    goto 1f
    rts
1:  r1 = sp
    sp = 0x01c20000
    [--sp] = {r0-r1, rets}
    call gate_target
    r2 = r0
    {r0-r1, rets} = [sp++]
    sp = r1
    /* The resident APP1 takes the LSB frequency, the original app
       receives the SPL's original r0 in the usual way. */
    r1 = 0x01c30000
    if (r2 == r1) goto 2f
    goto r2
2:  r0 = 60
    goto r2
