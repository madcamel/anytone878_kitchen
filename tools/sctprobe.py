#!/usr/bin/env python3
"""Ask the SCT3258 baseband which modes its firmware accepts (docs/sct3258/INTERFACE.md). Never transmits.
Reply `xx FID 00` = accepted, `xx 17 nn` = rejected. Changes chip state, so it reboots the radio at the
end. Radio idle on standby, debug-channel firmware required. Scratch RAM hcfg.SCRATCH must be unused."""
import struct
import time

import hcfg
from radio import Radio
r=Radio(); B=hcfg.SCRATCH
u32=lambda a: struct.unpack('<I',r.peek(a,4))[0]
assert r.peek(0x200001B1,1)==b'\0','TX active'
sem=u32(0x2000116C)
def raw(label,typ,fid,data,wait=1.0):
    for _ in range(200):
        if r.call(0x08096988,sem)[0]&0xffff: break
        time.sleep(.01)
    else: raise SystemExit('no sct lock')
    try:
        r.call(0x080872EC)                       # drain
        r.poke(B,bytes(data)+bytes(16-len(data)))
        r.poke(0x2000F6A0,bytes(48))
        r.poke(0x2000F8FC,b'\0\0')
        r.call(0x08087706,typ); r.call(0x08087718,fid,B)
        s=r.call(0x0808739E)[0]
        t0=time.time(); rep=b''
        while time.time()-t0<wait:
            got=r.call(0x080872EC)[0]
            if got:
                rep=r.peek(0x2000F6A0,48); break
            time.sleep(.01)
        dt=time.time()-t0
        tx=r.peek(0x2000F7CC,20)
        r.poke(0x2000F8FC,b'\0\0')
    finally: r.call(0x08096C1C,sem)
    n=6+struct.unpack('>H',rep[3:5])[0] if rep[:3]==b'\x84\xa9\x61' else 48
    print(f'{label:34s} send={s} tx={tx[3:16].hex(" ")}  reply({dt*1e3:.0f}ms)={rep.hex(" ")}')

raw('SW_VER query',0x23,0x32,[])
raw('bogus type 7: 47',0x07,0x47,[0x82,0,0,0,0])
raw('bogus type 7: 77 (CC)',0x07,0x77,[1])
raw('dPMR PROTOCOL_OPTION',0x03,0x55,[0])
raw('NXDN SR/RAN',0x06,0x77,[1])
raw('NXDN CALL_OPTION',0x06,0x47,[0x82,0,0,0,0],2)
raw('DCR CALL_OPTION',0x06,0x47,[0x42,0,0,0,0],2)
r.end()
r.reopen()
print('radio rebooted')
