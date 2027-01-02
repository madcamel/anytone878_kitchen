// VFO step (vfo_step, below 300 MHz): is this frequency in the 200 MHz band? Stock splits at exactly
// 200.000, so a step down from the lowest 200 MHz channel would land on the VHF side and bounce back.
// Called in place of `cmp r4, r0; bhi`: r4 = new frequency (10 Hz units). r0 and lr are free there.
__attribute__((naked, used)) void band220_split(void)
{
    __asm__ volatile(
        "movw r0, #0xEAC0\n"            // 190.00000 MHz = 19000000, between the two bands
        "movt r0, #0x0121\n"
        "cmp r4, r0\n"
        "it hi\n"
        "addhi lr, #0x68\n"             // the `bhi` target: the 200 MHz half
        "bx lr\n");
}
