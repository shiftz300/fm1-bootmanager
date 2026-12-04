/* SPDX-License-Identifier: GPL-3.0-only */
.section .text.entry,"ax",@progbits
.globl _start
_start:
    goto 1f
    rts
1:  r1 = sp
    sp = 0x01c20000
    [--sp] = {r0-r1, rets}
    call xip_target
    r2 = r0
    {r0-r1, rets} = [sp++]
    sp = r1
    if (r2 == 0) goto 3f
    r1 = 0x01c20000
    if (r2 != r1) goto 2f
    r0 = pairing_record
2:  goto r2
3:  rts
