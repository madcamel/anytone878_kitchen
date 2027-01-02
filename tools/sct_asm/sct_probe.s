; Instruction tester for tools/sct_compare.py, the same code on the chip and in the emulator.
; probe: r4 = seed, r5 = rounds, r6 = %fmode bits that may vary -> r4 = checksum, r5 = the last round's flags.
; Each round fills r0-r11, %guard, %fmode and 24 words of memory with pseudo-random values (half of them near 0,
; 7fff, 8000 or ffff), runs the instruction at `slot` once with interrupts off, and adds all registers, the flags and
; the memory to the checksum. r8 points into the memory block, r9 is a small index.
        .equ ST,0x6b60          ; r0-r11, guard, fmode
        .equ OUT,0x6b70         ; r0-r11, flags, guard
        .equ MEM,0x6b80         ; 24 words
        .equ VARS,0x6bb0        ; +0 random state, +1 checksum, +2 fmode mask, +3 rounds left, +4 imask
probe:  stdu  r1r0,[r12]-2
        stdu  r3r2,[r12]-2
        stu   r7,[r12]-1
        stdu  r9r8,[r12]-2
        stdu  r11r10,[r12]-2
        stdu  r15r14,[r12]-2
        mov   r0,%rpc
        mov   r1,%guard
        stdu  r1r0,[r12]-2
        mov   r0,%fmode
        stu   r0,[r12]-1
        li    r7,VARS
        st    r4,[r7+0]
        mov   r0,0
        st    r0,[r7+1]
        li    r15,OUT+14        ; the checksum covers these two unused words
        st    r0,[r15+0]
        st    r0,[r15+1]
        st    r6,[r7+2]
        st    r5,[r7+3]
round:  mov   r0,0
        mov   %fmode,r0
        li    r14,ST
        movl  %loop0,13
        movh  %loop0,0
fill1:  callp random
        stu   r4,[r14]+1
        agn0  fill1
        li    r14,MEM
        movl  %loop0,23
        movh  %loop0,0
fill2:  callp random
        stu   r4,[r14]+1
        agn0  fill2
        li    r7,VARS
        li    r14,ST+8
        ld    r4,[r14+0]        ; r8 = MEM + 8..15
        li    r5,7
        and   r4,r5
        li    r5,MEM+8
        add   r4,r5
        st    r4,[r14+0]
        ld    r4,[r14+1]        ; r9 = 0..3
        mov   r5,3
        and   r4,r5
        st    r4,[r14+1]
        li    r14,ST+13
        ld    r4,[r14+0]
        ld    r5,[r7+2]
        and   r4,r5
        st    r4,[r14+0]
        li    r15,OUT+12
        li    r14,VARS+4
        mov   r4,%imask
        st    r4,[r14+0]
        bitc  %imask,15
        nop
        nop
        nop
        li    r14,ST
        lddu  r1r0,[r14]+2
        lddu  r3r2,[r14]+2
        lddu  r5r4,[r14]+2
        lddu  r7r6,[r14]+2
        lddu  r9r8,[r14]+2
        lddu  r11r10,[r14]+2
        ldu   r13,[r14]+1
        mov   %guard,r13
        ldu   r13,[r14]+1
        mov   %fmode,r13
        movl  r13,0
        movh  r13,0
        mov   %hwflag,r13
        nop
        nop
        nop
        nop
slot:   nop
        nop
        nop
        nop
        mov   r13,%hwflag
        stu   r13,[r15]+1
        mov   r13,%guard
        st    r13,[r15+0]
        movl  r13,0
        movh  r13,0
        mov   %fmode,r13
        nop
        nop
        li    r15,OUT
        stdu  r1r0,[r15]+2
        stdu  r3r2,[r15]+2
        stdu  r5r4,[r15]+2
        stdu  r7r6,[r15]+2
        stdu  r9r8,[r15]+2
        stdu  r11r10,[r15]+2
        li    r14,VARS+4
        ld    r13,[r14+0]
        mov   %imask,r13
        ld    r4,[r15+0]        ; keep v gv c ge gt z; the sticky and reserved bits are not modelled
        li    r5,0x0678
        and   r4,r5
        st    r4,[r15+0]
        li    r7,VARS
        ld    r6,[r7+1]
        li    r14,OUT
        movl  %loop0,39         ; OUT, the 2 words after it, and MEM
        movh  %loop0,0
sum:    ldu   r4,[r14]+1
        xor   r6,r4
        callp mix
        agn0  sum
        st    r6,[r7+1]
        ld    r4,[r7+3]
        addsi r4,-1
        st    r4,[r7+3]
        bz    finish
        br    round
finish: ld    r4,[r7+1]
        li    r15,OUT+12
        ld    r5,[r15+0]
        ld    r0,[r12+1]
        mov   %fmode,r0
        ld    r0,[r12+2]
        mov   %rpc,r0
        ld    r0,[r12+3]
        mov   %guard,r0
        mov   r6,r12
        addsi r6,4
        lddu  r15r14,[r6]+2
        lddu  r11r10,[r6]+2
        lddu  r9r8,[r6]+2
        ldu   r7,[r6]+1
        lddu  r3r2,[r6]+2
        ld    r0,[r6+0]
        ld    r1,[r6+1]
        addsi r6,1
        mov   r12,r6
        ret
; r6 = r6 xor-shifted
mix:    mov   r5,r6
        shll  r5,7
        xor   r6,r5
        mov   r5,r6
        shrl  r5,9
        xor   r6,r5
        mov   r5,r6
        shll  r5,8
        xor   r6,r5
        mov   r5,0x5
        add   r6,r5
        ret
; r4 = next random word, half of them made extreme
random: mov   r13,%rpc
        stu   r13,[r12]-1
        li    r7,VARS
        ld    r6,[r7+0]
        callp mix
        mov   r4,r6
        callp mix
        st    r6,[r7+0]
        ld    r13,[r12+1]
        mov   %rpc,r13
        addsi r12,1
        bitt  r6,9
        bz    rdone
        bitt  r6,10
        bz    rhigh
        li    r5,0x8001
        and   r4,r5
        ret
rhigh:  li    r5,0x7ffe
        or    r4,r5
rdone:  ret

; branches: r4 r5 = operands -> r4 = one bit per condition taken after cmp r4,r5
branches:
        mov   r6,0
        cmp   r4,r5
        bz    b0
        bits  r6,0
b0:     cmp   r4,r5
        bnz   b1
        bits  r6,1
b1:     cmp   r4,r5
        bge   b2
        bits  r6,2
b2:     cmp   r4,r5
        blt   b3
        bits  r6,3
b3:     cmp   r4,r5
        bgt   b4
        bits  r6,4
b4:     cmp   r4,r5
        ble   b5
        bits  r6,5
b5:     cmp   r4,r5
        bov   b6
        bits  r6,6
b6:     cmp   r4,r5
        bnov  b7
        bits  r6,7
b7:     cmp   r4,r5
        bc    b8
        bits  r6,8
b8:     cmp   r4,r5
        bnc   b9
        bits  r6,9
b9:     mov   r4,r6
        ret

; circular buffers over MEM: r4 = ring length, r5 = start offset -> r4 = checksum. r14 steps by 1 and by 2 with loads and
; stores, r15 with pairs, which straddle the end of an odd ring.
circ:   stu   r7,[r12]-1
        stdu  r15r14,[r12]-2
        mov   r7,%rpc
        stu   r7,[r12]-1
        mov   r7,%imask
        stu   r7,[r12]-1
        li    r7,VARS
        mov   r13,%cb0_beg
        st    r13,[r7+0]
        mov   r13,%cb0_end
        st    r13,[r7+1]
        mov   r13,%cb1_beg
        st    r13,[r7+2]
        mov   r13,%cb1_end
        st    r13,[r7+3]
        bitc  %imask,15
        nop
        nop
        nop
        li    r13,MEM
        mov   %cb0_beg,r13
        mov   %cb1_beg,r13
        add   r13,r4
        mov   %cb0_end,r13
        mov   %cb1_end,r13
        li    r14,MEM
        add   r14,r5
        mov   r15,r14
        bits  %smode,2
        bits  %smode,3
        nop
        nop
        nop
        mov   r6,0
        movl  %loop0,30
        movh  %loop0,0
cloop:  ldu   r13,[r14]+1
        xor   r6,r13
        stu   r6,[r14]+2
        lddu  r5r4,[r15]+2
        xor   r6,r4
        shll  r6,1
        add   r6,r5
        stdu  r5r4,[r15]+2
        xor   r6,r15
        add   r6,r14
        agn0  cloop
        bitc  %smode,2
        bitc  %smode,3
        nop
        nop
        ld    r13,[r7+0]
        mov   %cb0_beg,r13
        ld    r13,[r7+1]
        mov   %cb0_end,r13
        ld    r13,[r7+2]
        mov   %cb1_beg,r13
        ld    r13,[r7+3]
        mov   %cb1_end,r13
        ld    r13,[r12+1]
        mov   %imask,r13
        ld    r13,[r12+2]
        mov   %rpc,r13
        addsi r12,2
        mov   r4,r6
        ld    r14,[r12+1]
        ld    r15,[r12+2]
        ld    r7,[r12+3]
        addsi r12,3
        ret
