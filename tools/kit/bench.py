"""kit.bench : borrow the radio for a measurement and always give it back as it was."""
import time
from contextlib import contextmanager

POWER_SAVE, DUAL_WATCH = 0x0B, 0x2D              # radio_settings offsets


def assert_idle(r):
    """Stop unless the radio is on the standby screen and not transmitting."""
    if r.u8("screen_id") or r.u8("rf_tx_active"):
        raise SystemExit("the radio is not idle on the standby screen")


@contextmanager
def quiet(c):
    """Power save and dual watch off (RAM only) inside the block; then put back and the radio's own channel retuned.
    c: kit.chip.Chip"""
    r = c.r
    assert_idle(r)
    base = r.addr("radio_settings")
    saved = {o: r.peek(base + o, 1) for o in (POWER_SAVE, DUAL_WATCH)}
    try:
        for o in saved:
            r.poke(base + o, b"\0")
        yield
    finally:
        for o, v in saved.items():
            r.poke(base + o, v)
        c.retune()
        print("restored to %.4f MHz" % (r.u32("rx_freq_a") / 1e5), flush=True)


def listen_on(c, mhz, settle=1.0):
    """Receive on any frequency. Skips the region clamp, so NEVER key the radio after it; kit.bench.quiet undoes it."""
    f = round(mhz * 1e5)
    c.w32("rx_freq_a", f)
    c.w32("rx_freq_b", f)
    c.call("rf_freq_select_active")
    c.call("rf_cmd_post", 1)
    time.sleep(settle)
    if c.u32("rx_freq_10hz") != f:
        raise IOError("the radio did not tune to %.4f MHz" % mhz)
