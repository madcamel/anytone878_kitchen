#!/usr/bin/env python3
"""Hardware watchdog for debugging: if the radio's firmware hangs, it power cycles by itself instead of needing hands.

  watchdog.py restart          power cycle the radio now, wait for it, set its clock (~20 s)
  watchdog.py wait             wait until the radio answers (after a hang), then set its clock
  watchdog.py clock            set the radio's clock from this computer

In a script, use `Guarded()` in place of `radio.Radio()`: it starts the MCU's independent watchdog (IWDG, ~26 s) and
feeds it with every command, so as long as commands get answers nothing happens. `sleep()` feeds while waiting.
Once started, the watchdog can't be stopped: when the script ends, the radio power cycles ~26 s later (that also
undoes everything poked into RAM). `restart_radio()` does it at once and waits.

An MCU reset is a full power cycle here: it lets go of the power-hold latch (PC3) and the switch, still on, starts the
radio again. That loses the clock, so both ways set it afterwards. With the switch off the radio stays off.
A hung USB handler can't be told to restart, so the watchdog must be running before the thing that hangs."""
import struct
import sys
import time

import hcfg
from radio import Radio

IWDG = 0x40003000                               # KR, +4 PR, +8 RLR
SECONDS = 26                                    # the longest it does: 4096 * 256 / 40 kHz
OSTIME, INIT_STEPS, SCRATCH = 0x20001328, 0x20001200, hcfg.SCRATCH
CLOCK_SET, CLOCK_GET, CLOCK_DAY = 0x080623e6, 0x0806226c, 0x20000c92


class Guarded(Radio):
    fed = None                                  # time of the last feed; None = watchdog not started

    def __init__(self, timeout=3, **kw):
        super().__init__(timeout=timeout, **kw)
        self._reg(0, 0x5555); self._reg(4, 6); self._reg(8, 0xfff); self._reg(0, 0xAAAA); self._reg(0, 0xCCCC)
        self.fed = time.time()

    def _reg(self, off, v): self.poke(IWDG + off, struct.pack('<I', v), any_addr=True)

    def feed(self):
        self.fed = time.time()                  # first: the poke below comes back through xfer
        self._reg(0, 0xAAAA)

    def xfer(self, *a, **kw):
        r = super().xfer(*a, **kw)
        if self.fed and r and time.time() - self.fed > 4: self.feed()
        return r

    def sleep(self, s):
        end = time.time() + s
        while (left := end - time.time()) > 0:
            time.sleep(min(left, 4)); self.feed()


def release(r):
    for f in (r.s.close, r.lock.close):
        try: f()
        except Exception: pass


def set_clock(r):
    t = time.localtime(time.time() + .3)
    r.poke(SCRATCH, struct.pack('<BBBBHBB', t.tm_hour, t.tm_min, t.tm_sec, 0, t.tm_year, t.tm_mon, t.tm_mday))
    r.call(CLOCK_SET, SCRATCH)
    r.poke(CLOCK_DAY, b'\0\0')                  # makes the firmware work out the date again
    r.poke(SCRATCH, bytes(8)); r.call(CLOCK_GET, SCRATCH, 0, 0)
    h, m, s, _, y, mo, d = struct.unpack('<BBBBHBB', r.peek(SCRATCH, 8))
    r.poke(CLOCK_DAY, b'\0\0')
    got = time.mktime((y, mo, d, h, m, s, 0, 0, -1)) if 2000 < y < 2100 else 0
    if abs(got - time.time()) > 3: raise IOError('the clock did not take: %04d-%02d-%02d %02d:%02d:%02d' % (y, mo, d, h, m, s))


def wait_radio(limit=60, quiet=False):
    """Wait until the firmware is up and its baseband start-up is done; set the clock."""
    t0 = time.time()
    while time.time() - t0 < limit:
        r = None
        try:
            r = Radio(); r.s.write_timeout = 1
            if struct.unpack('<I', r.peek(OSTIME, 4))[0] * .005 > 8 and r.peek(INIT_STEPS, 1) == b'\0':
                set_clock(r)
                if not quiet: print('radio is up, clock set to %s' % time.strftime('%F %T'))
                return True
        except (Exception, SystemExit): pass
        finally:
            if r: release(r)
        time.sleep(1)
    raise SystemExit('the radio did not come back within %d s: switch it off and on' % limit)


def restart_radio(limit=60):
    r = Radio(); r.s.write_timeout = 1
    try: r.poke(0xE000ED0C, struct.pack('<I', 0x05FA0004), any_addr=True)      # system reset request
    except Exception: pass                                                     # it is gone before it can answer
    release(r); time.sleep(3)
    return wait_radio(limit)


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) == 2 else ''
    if cmd == 'restart': restart_radio()
    elif cmd == 'wait': wait_radio(300)
    elif cmd == 'clock': set_clock(Radio()); print('clock set')
    else: sys.exit(__doc__)
