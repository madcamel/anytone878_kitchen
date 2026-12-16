"""ais_regdump.py [MHz] : AT1846S mode registers + page-1 AGC table, read under the bus lock (no writes
except the 0x7F page select). With MHz, first retunes the RX there (receive only). Run from tools/."""
import sys, time
sys.path.insert(0, ".")
import aiscap as C
from radio import Radio
r = Radio(); c = C.Cap(r)
if len(sys.argv) > 1:
    f = round(float(sys.argv[1]) * 1e5)
    c.w32(0x200003C4, f); c.w32(0x200003C8, f)
    c.call("rf_freq_select_active"); c.call("rf_cmd_post", 1); time.sleep(1.2)
print("rx %.4f MHz" % (c.u32(C.RX_FREQ) / 1e5))
P0 = (0x0A, 0x15, 0x30, 0x32, 0x33, 0x34, 0x3A, 0x3C, 0x3F, 0x44, 0x48, 0x56, 0x58, 0x5A, 0x60, 0x62, 0x63, 0x65, 0x66)
print("page0 " + " ".join("%02x=%04x" % (k, c.chip("at1846_read_reg", k)) for k in P0))
sem = c.u32(C.BUS_SEM)
for _ in range(100):
    if c.call("OSSemAccept", sem): break
    time.sleep(0.01)
else:
    sys.exit("bus busy")
try:
    c.call("at1846_write_reg", 0x7F, 1)
    p1 = [(k, c.call("at1846_read_reg", k) & 0xFFFF) for k in (0x06, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x12)]
finally:
    c.call("at1846_write_reg", 0x7F, 0)
    c.call("OSSemPost", sem)
print("page1 " + " ".join("%02x=%04x" % kv for kv in p1))
