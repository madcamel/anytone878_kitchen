"""kit.chip : reach the AT1846S RF chip from the PC without racing the firmware for its bus."""
import struct
import time
from contextlib import contextmanager


class Chip:
    """c = Chip(radio.Radio()). Calls firmware functions by name and holds at1846_bus_sem around chip access."""
    def __init__(self, r):
        self.r = r

    def u32(self, a):
        return self.r.u32(a)

    def w32(self, a, v):
        """Write a word anywhere, peripherals included."""
        self.r.poke(a, struct.pack("<I", v & 0xFFFFFFFF), any_addr=True)

    def call(self, name, *args):
        """Call a firmware function by name, return r0."""
        return self.r.call(name, *args)[0]

    @contextmanager
    def bus(self, page=0):
        """Hold the firmware's AT1846S bus semaphore for several accesses, with register page `page`
        selected (0x7F). Page 0 is always selected again before the semaphore is released. Inside, use call()
        with at1846_read_reg / at1846_write_reg; never functions that take the semaphore themselves (chan_apply, rf_*)."""
        sem = self.u32("at1846_bus_sem")
        for _ in range(200):
            if self.call("OSSemAccept", sem) & 0xFFFF:
                break
            time.sleep(0.01)
        else:
            raise IOError("AT1846S bus busy")
        try:
            try:
                if page:
                    self.call("at1846_write_reg", 0x7F, page)
                yield
            finally:
                if page:
                    self.call("at1846_write_reg", 0x7F, 0)
        finally:
            self.call("OSSemPost", sem)

    def chip(self, fn, *args):
        """One AT1846S access under the bus semaphore."""
        with self.bus():
            return self.call(fn, *args) & 0xFFFF

    def read(self, reg):
        """Read a page 0 register."""
        return self.chip("at1846_read_reg", reg)

    def write(self, regs, page=0):
        """Write {register: value}, in order, on one page."""
        with self.bus(page):
            for reg, v in regs.items():
                self.call("at1846_write_reg", reg, v)

    def rssi(self, n=15):
        """(RSSI, noise) as medians of n readings of register 0x1B."""
        v = sorted(self.read(0x1B) >> 8 for _ in range(n)), sorted(self.read(0x1B) & 0xFF for _ in range(n))
        return v[0][n // 2], v[1][n // 2]

    def retune(self):
        """Back to the radio's own channel through the stock path; also undoes changed chip registers."""
        self.call("sides_reload_freqs")
        self.call("chan_apply")
        self.call("rf_cmd_post", 1)
        time.sleep(0.5)
