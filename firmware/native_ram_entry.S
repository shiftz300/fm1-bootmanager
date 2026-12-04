/* SPDX-License-Identifier: GPL-3.0-only */
/* Cold SPL handoff, r0 is the board parameter pointer. Load the KRB1 app at
 * its linked address; the installation package supplies the two words. */
.section .text
.globl _start
_start:
    goto 1f
    rts
1:  cli
    r1 = descriptor
    r2 = [r1++]
    r3 = [r1++]
    r4 = r2
2:  r5 = [r1++]
    [r2++] = r5
    r3 += -1
    if (r3 != 0) goto 2b
    csync
    goto r4
    .balign 4
descriptor:
