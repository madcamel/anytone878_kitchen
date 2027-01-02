; CRC-16/CCITT (polynomial 1021) of a word buffer, high byte of each word first.
;   r4 = data address, r5 = number of words, r6 = start value -> r4 = CRC
; A leaf in the firmware's calling convention: changes r4 r5 r6 r13, %loop0 %loop1 and flags. Uses no shra, so
; the %fmode rounding bits don't matter. Test: tools/zsp400asm.py selftest
crc16:  cmp   r5,0
        ble   done
        addsi r5,-1
        mov   %loop0,r5         ; agn runs count + 1 times
        li    r5,0x1021
word:   ldu   r13,[r4]+1
        xor   r6,r13
        movl  %loop1,15
        movh  %loop1,0
bit:    cmp   r6,0              ; top bit set?
        bge   zero
        shll  r6,1
        xor   r6,r5
        br    next
zero:   shll  r6,1
next:   agn1  bit
        agn0  word
done:   mov   r4,r6
        ret
