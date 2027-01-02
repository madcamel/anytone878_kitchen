; Our own code for the SCT3258, put on the chip by tools/sct_run.py without writing any flash: the boot loader the
; MCU sends at reset carries this in place of its unused debug monitor. The loader's jump to the main program goes
; through `install`, which copies `resident` over the main program's own debug monitor (0088-02d2), reached only from
; the debug interrupt. (Not fb10-fb87: the program still calls the loader's fb1c and fb32 to unpack overlays.)
; Data memory from MBOX is the mailbox; it is unused by the 07BA application.
        .equ MBOX,0x6b00        ; +0 function, +1..3 its r4 r5 r6, +4 its stack argument, +5 +6 returned r4 r5

        .org 0xf81c
install:
        li    r4,resident
        li    r5,blob
        movl  %loop0,lo(end-resident-1)
        movh  %loop0,hi(end-resident-1)
        nop
        bits  %smode,4          ; stores and loads in code memory
        bits  %smode,5
        br    copy
        nop
copy:   ldu   r6,[r5]+1
        nop
        stu   r6,[r4]+1
        agn0  copy
        bitc  %smode,4
        bitc  %smode,5
        biti  %smode,9          ; drop cached instructions, as the chip's debug monitor does after a write
        nop
        nop
        call  r7                ; what the loader does here: start the program
blob:                           ; the resident words follow here

; ---- resident part, assembled for its final address ----
        .org 0x0088
resident:
run:                            ; write handler for a host field: call the function in the mailbox
        stu   r0,[r12]-1
        mov   r0,%rpc
        stu   r0,[r12]-1
        mov   r0,%loop0
        stu   r0,[r12]-1
        mov   r0,%loop1
        stu   r0,[r12]-1
        li    r13,MBOX
        ldu   r0,[r13]+1
        ldu   r4,[r13]+1
        ldu   r5,[r13]+1
        ldu   r6,[r13]+1
        ld    r13,[r13+0]
        stu   r13,[r12]-1
        call  r0
        addsi r12,1
        li    r13,MBOX+5
        stu   r4,[r13]+1
        st    r5,[r13+0]
        ld    r0,[r12+1]
        mov   %loop1,r0
        addsi r12,1
        ld    r0,[r12+1]
        mov   %loop0,r0
        ld    r0,[r12+2]
        mov   %rpc,r0
        ld    r0,[r12+3]
        addsi r12,3
        mov   r4,0              ; accepted
        ret

code_write:                     ; r4 = code address, r5 = data address, r6 = words. Interrupts are off for each store:
        mov   r13,%imask        ; with smode bit 4 set, one would push its registers into code memory
        addsi r6,-1
        mov   %loop0,r6
cw:     ldu   r6,[r5]+1
        bitc  %imask,15
        nop
        nop
        bits  %smode,4
        nop
        nop
        stu   r6,[r4]+1
        nop
        nop
        bitc  %smode,4
        nop
        nop
        mov   %imask,r13
        agn0  cw
        biti  %smode,9
        nop
        nop
        ret

code_read:                      ; r4 = data address, r5 = code address, r6 = words
        mov   r13,%imask
        addsi r6,-1
        mov   %loop0,r6
cr:     bitc  %imask,15
        nop
        nop
        bits  %smode,5
        nop
        nop
        ldu   r6,[r5]+1
        nop
        nop
        bitc  %smode,5
        nop
        nop
        mov   %imask,r13
        stu   r6,[r4]+1
        agn0  cr
        ret
