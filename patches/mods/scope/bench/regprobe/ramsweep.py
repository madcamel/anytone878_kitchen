"""ramsweep.py : time real sweeps on the radio's own CPU (host-paced steps can't: USB alone costs milliseconds).

Loads ramsweep.c into free RAM and runs it with any filter / AGC / averaging bits and dwell, against a slow
reference sweep of the same steps. RX only, RAM only, restores on exit. It borrows the closed scope's waterfall
memory for results and makes the scope start empty afterwards. Needs an image with the scope mod.

    ramsweep.py START_MHZ STEPS DWELL_MS[,DWELL_MS..]      12.5 kHz steps, e.g.  ramsweep.py 162 80 1,1.5,2,6

Prints ms per step, the floor, and how far each run is off the 12 ms reference, for quiet steps and for carriers."""
import os
import statistics as st
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
sys.path[:0] = [str(Path(__file__).parent), str(ROOT / "tools")]
import hcfg  # noqa: E402
import probe as P  # noqa: E402
import scope as S  # noqa: E402  (tools/scope.py)


def code():
    """ramsweep.c as position-independent bytes"""
    with tempfile.TemporaryDirectory() as d:
        o = os.path.join(d, "s.o")
        subprocess.run([hcfg.clang(), "--target=thumbv7em-none-eabi", "-mfloat-abi=soft", "-Os", "-ffreestanding", "-fno-pic", "-mno-movt",
                        "-c", str(Path(__file__).with_suffix(".c")), "-o", o], check=True)
        subprocess.run(["llvm-objcopy", "-O", "binary", "-j", ".text", o, o + "b"], check=True)
        return open(o + "b", "rb").read()


class Sw:
    def __init__(s):
        c=code(); s.g=P.Rig(); s.r=s.g.r; m=s.r.mods()
        global PA,CA,OA
        PA=(max(x['ram']+x['ram_len'] for x in m.values())+15)&~15; CA=PA+64; s.st=m['scope']['ram']; OA=s.st+568   # O_WF
        assert CA+len(c)<=0x20018000, 'no free RAM: build fewer mods'
        assert s.r.peek(s.st+4,1)[0]==0 and s.r.peek(0x20000951,1)[0]==0, 'close the scope first'
        s.r.poke(CA,c); assert b''.join(s.r.peek(CA+i,min(128,len(c)-i)) for i in range(0,len(c),128))==c
        s.snap5a=s.g.snap[0x5A]; s.touched=set()
    def conf(s,avg=2,b12=1,b13=0,x={}):
        s.v30=s.g.V30^(b12<<12)^(b13<<13)
        regs={0x33:0x44dd,0x5A:(s.snap5a&~0x0e00)|avg<<9}; regs.update(x)
        for k in s.touched-set(regs): s.g.sc.wr(k,s.g.snap[k])
        for k,v in regs.items(): s.g.sc.wr(k,v)
        s.touched|=set(regs)
    def pwm(s,f):
        s.g.sc.track(f); return struct.unpack('<I',s.r.peek(S.TRACK_CCR,4))[0]
    def sweep(s,f0,step,n,ms,nread=3,chunk_ms=250):
        out=b''; tot=su=rd=0; per=ms+1.5; s.g.sc.frontend(f0)
        pa,pb=s.pwm(f0),s.pwm(f0+step*n); i=0
        s.g.lock()
        try:
            while i<n:
                m=min(n-i,max(1,int(chunk_ms/per)),1200)
                # one lead-in step so each chunk starts from a real neighbour hop
                l=1 if i else 0; w=round((f0+step*(i-l))*16000)
                s.r.poke(PA,struct.pack('<IiIIIIIiI',w,round(step*16000),m+l,int(ms*120000),s.v30,nread,int(pa+(pb-pa)*(i-l)/n),int((pb-pa)/n*256),OA))
                assert s.r.call(CA|1,PA)[0]==m+l
                b=b''.join(s.r.peek(OA+k,min(192,2*(m+l)-k)) for k in range(0,2*(m+l),192)); out+=b[2*l:]
                t,u,v=struct.unpack('<3I',s.r.peek(PA+36,12)); q=m/(m+l); tot+=t*q; su+=u*q; rd+=v*q; i+=m
        finally: s.g.unlock()
        s.t=(tot/n/120000,su/n/120000,rd/n/120000)
        return list(out[::2]),list(out[1::2])
    def close(s):
        s.r.poke(s.st,bytes(4))                    # the scope's MAGIC: it starts empty next time
        for k in s.touched: s.g.sc.wr(k,s.g.snap[k])
        s.g.close()


if __name__=='__main__':
    f0,n=float(sys.argv[1]),int(sys.argv[2]); w=Sw()
    try:
        w.conf(2,1,1); ref=[st.median(v) for v in zip(*(w.sweep(f0,.0125,n,12)[0] for _ in range(3)))]; fl=st.median(ref)
        print('reference: floor %d, %d carriers (8 dB up)'%(fl,sum(v>=fl+8 for v in ref)))
        for ms in map(float,sys.argv[3].split(',')):
            v=w.sweep(f0,.0125,n,ms)[0]; q=[a-b for a,b in zip(v,ref) if b<fl+4]; c=[a-b for a,b in zip(v,ref) if b>=fl+8]
            print('%4.1f ms: %.2f ms per step, quiet %+.1f (sd %.1f), carriers %s'%(ms,w.t[0],st.mean(q),st.pstdev(q),'%+.1f, worst %+d'%(st.mean(c),min(c)) if c else '-'),flush=True)
    finally: w.close()
