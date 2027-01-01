; Carried by the SCT3258 boot loader that the MCU sends at every reset, in place of the loader's unused debug
; monitor. The loader's jump to the program it loaded (fa98, `call r7`) comes here first. Finds
; voice_id_insert_bit by its first four words, makes it return at once, starts the program.
; Changes the chip's RAM only. No match (unknown version, flash updater): nothing is changed.
        .org 0xf81c
install:
        li    r5,places
        bits  %smode,4          ; stores and loads in code memory: no stack until this is undone
        bits  %smode,5
        nop
        nop
next:   ldu   r4,[r5]+1
        nop
        cmp   r4,0
        bz    done
        ld    r6,[r4+0]
        li    r13,0xb916        ; mov r6,%rpc
        cmp   r6,r13
        bnz   next
        ld    r6,[r4+1]
        li    r13,0x6f7c        ; stu r7,[r12]-1
        cmp   r6,r13
        bnz   next
        ld    r6,[r4+2]
        li    r13,0x2708        ; movl r7,0x8
        cmp   r6,r13
        bnz   next
        ld    r6,[r4+3]
        li    r13,0x6b8c        ; stdu r9r8,[r12]-2
        cmp   r6,r13
        bnz   next
        li    r6,0xbf01         ; ret
        st    r6,[r4+0]
done:   nop
        nop
        bitc  %smode,4
        bitc  %smode,5
        biti  %smode,9          ; drop cached instructions
        nop
        nop
        call  r7                ; what the loader does here
places: .word 0x26ba,0x2718,0x26ae,0x2676,0      ; 07BA 07BF, 05NJ, 06PN, 07B5
