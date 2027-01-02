/* RAM-loaded sweep for measuring real retune+settle+read timing on the radio's own CPU. RX only. */
typedef unsigned u32; typedef unsigned short u16; typedef unsigned char u8;
struct P { u32 w0; int dw; u32 n, dwell; u32 v30, nread; u32 pwm; int dpwm; u8 *out; u32 total, setup, rd; };
#define WR ((void(*)(u32,u32))0x0807a6fdu)
#define RD ((u32(*)(u32))0x0807a73bu)
#define PWM ((void(*)(u32))0x0807b345u)
#define CYC (*(volatile u32*)0xE0001004)
u32 sweep(struct P *p) {
    *(volatile u32*)0xE000EDFC |= 1u<<24; *(volatile u32*)0xE0001000 |= 1;
    u32 T=CYC, w=p->w0, su=0, rdc=0; int q=(int)(p->pwm<<8);
    for (u32 i=0;i<p->n;i++, w+=p->dw, q+=p->dpwm) {
        u32 a=CYC;
        PWM((u32)q>>8);
        WR(0x29,w>>16); WR(0x2A,w&0xFFFF); WR(0x30,p->v30&~0x20u); WR(0x30,p->v30);
        u32 t0=CYC; su+=t0-a;
        while (CYC-t0<p->dwell) ;
        u32 b=CYC, x=RD(0x1B)&0xFFFF;
        if (p->nread==3) { u32 y=RD(0x1B)&0xFFFF, z=RD(0x1B)&0xFFFF;
            x = x>y ? (y>z?y:(x>z?z:x)) : (x>z?x:(y>z?z:y)); }
        rdc+=CYC-b;
        p->out[2*i]=x>>8; p->out[2*i+1]=x;
    }
    p->total=CYC-T; p->setup=su; p->rd=rdc; return p->n;
}
