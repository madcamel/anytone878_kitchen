#!/usr/bin/env python3
"""Build a firmware image = baseline (band-unlock r1 + debug channel) + any set of mods.

    .venv/bin/python -I patches/modbuild.py [--model uvii] [--hw-aprs|--no-hw-aprs] [--no-snake] MOD [MOD...]  -> out/D878UV_V4.00_base+MOD+.../
    .venv/bin/python -I patches/modbuild.py --list

--model uvii builds for the D878UVII: same mods, same UV addresses in mods and annotations/, translated
by patches/model.py (hook sites, firmware symbols, stock RAM end); emulation tests run on the UVII image.
--hw-aprs / --no-hw-aprs: the radio has the APRS board (default: yes on the UVII, no on the UV; a few
UVs have it too). With it, hooks marked sw_aprs=True are left out, sources see HW_APRS=1, a mod with
HW_APRS_REFUSE is refused, RAM_HW_APRS (if a mod has it) replaces RAM, and the output directory gets "_hwaprs"/"_swaprs" when that isn't the model's default.
The mods in DEFAULT_MODS go into every image without being named, last in the table; --no-<name> leaves
one out, and the output directory then gets "_no<name>".

Baseline: out/D878UV_V4.00_bandunlock_r1_dbg2 (patches/mkpatch_bandunlock.py uv, then
patches/mkpatch_debug.py; for the UVII both with uvii); those two stay in place in dead library code and are always present.

Mods live in patches/mods/<name>/: mod.py (NAME, VERSION, RAM bytes, optional RAM_BOOT bytes, SOURCES,
HOOKS, test()) and C
sources. Each mod is compiled on its own (clang, Thumb-2, soft-float, no writable data) and linked by
patches/elflink.py into the MOD AREA; firmware names resolve from annotations/ (patches/mods/fw.h
declares them), the mod's RAM slice is MOD_RAM..MOD_RAM_END, its boot-RAM slice MOD_BOOT_RAM..MOD_BOOT_RAM_END.
Optional mod.prebuild(dir): runs before compiling and may write generated headers into dir (on the
include path), e.g. the selfflash mod's pre-linked flasher blob.

Mod area (flash after the stock image, never touched by the app; see OVERVIEW "Image"):
  0x080E7600-0x080E77FF  0xFF (rest of the image's last page)
  0x080E7800             header: "D878MODS" u16 format=1 u16 count u32 area_end, then count x 32 B
                         {char name[12]; u16 version; u16 boot_len; u32 code; u32 code_len; u32 ram; u32 ram_len}
  0x080E7C00..           mod code, 16-byte aligned, in command-line order
  ..0x080F57FF           0xFF padding (overwrites stale data from older firmware: deterministic flash)
Mod RAM: initial SP (UV 0x20015720, UVII 0x20015858)-0x20017FFF, slices 8-byte aligned in command-line order.
Boot RAM (RAM_BOOT): 0x200018A0-0x20001EFF, the bottom of AppTaskStart's 2 KB stack, which is dead once
that task suspends itself for good at the end of boot (it only ever touches the top ~170 B). Zeroed at
every boot (stock ZI), so nothing survives a reset; for buffers used after boot (scope's task stack).
Slices 8-byte aligned in table order from BOOT0; the table stores only boot_len, so readers derive each
address the same way (tools/radio.py mods()).

Independence rules (enforced): a hook's bytes must match the baseline image AND the stock image (no
overlap with baseline patches) and may not overlap another selected mod's hook; mods share nothing
else. Mods that hook the same site are either/or (e.g. capture vs aprs_rx), with two exceptions:
identical symbol-free patches, and chainable hooks. Hook replacement code is assembled at the site
with keystone; `{symbol}` names refer to the mod's own symbols and must produce exactly len(orig)
bytes.

Hook chaining: a hook may declare next="NAME" and stock="firmware_function". The mod calls NAME
(declared extern in its C) for everything it doesn't handle itself, instead of the firmware function.
NAME resolves to the previous mod's handler at that site, or to `stock` for the first one; the site
branches to the last mod named on the command line. A chained handler must work in either position,
so it may not rely on being called, or on the next one doing nothing. In a mod's emulation test the
other mods' handlers are bypassed (they jump to `stock`).
"""
import hashlib
import importlib.util
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from keystone import KS_ARCH_ARM, KS_MODE_THUMB, Ks

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tools"))
import elflink  # noqa: E402
import hcfg  # noqa: E402
import model as MODEL  # noqa: E402
import modemu  # noqa: E402

BASE = hcfg.BASE
MODS = HERE / "mods"
BASELINE_SHA = {"uv": "52ad22053fbfa64615bada2bbf5242b5e9630430049aab1244cb2538e2a033c8",
                "uvii": "86b9c9bcefbb89b3040be348ebcf0b9cb0c5bffd45940f6c8f073f9889aa0749"}


def baseline_path(model):
    p = "%s_bandunlock_r1_dbg2" % hcfg.MODELS[model]["stem"].rsplit("_", 1)[0]
    return hcfg.OUT / p / (p + ".bin")


AREA = 0x080E7800
AREA_END = 0x080F5800            # firmware's own SPI->flash copy area starts here (bg_picture_to_flash)
CODE0 = 0x080E7C00
MAGIC = b"D878MODS"
FORMAT = 1
DEFAULT_MODS = ["snake"]         # in every image unless --no-<name>
MAX_MODS = (CODE0 - AREA - 16) // 32
RAM_END = 0x20018000                            # mod RAM: from the image's initial SP (stock RAM end) to here
BOOT0, BOOT_END = 0x200018A0, 0x20001F00        # AppTaskStart stack bottom; ~400 B margin below its boot high-water
CFLAGS = ["--target=thumbv7em-none-eabi", "-mcpu=cortex-m4", "-mthumb", "-mfloat-abi=soft", "-Os",
          "-ffreestanding", "-fno-builtin", "-fomit-frame-pointer", "-nostdlib", "-fno-common", "-fno-pic",
          "-fno-unwind-tables", "-fno-asynchronous-unwind-tables", "-fno-exceptions",
          "-Wall", "-Wextra", "-Werror", "-std=c11"]


def sha(b):
    return hashlib.sha256(b).hexdigest()


def load_mod(name):
    d = MODS / name
    spec = importlib.util.spec_from_file_location("mod_" + name, d / "mod.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.NAME == name and len(name.encode()) <= 11, "bad NAME in %s" % d
    m.DIR = d
    return m


def firmware_symbols(model="uv"):
    """name -> (addr, is_function) from annotations/ (or the model's translated copy)."""
    out = {}
    d = MODEL.get(model).annot
    for line in (d / "names.txt").read_text().splitlines():
        f = line.split()
        if len(f) == 2:
            out[f[1]] = (int(f[0], 16), True)
    for line in (d / "globals.txt").read_text().splitlines():
        f = line.split("#")[0].split()
        if len(f) >= 2:
            out[f[1]] = (int(f[0], 16), False)
    return out


def can_share(a, b):
    """May two mods' hooks sit on the same site?"""
    if (a["site"], a["orig"]) != (b["site"], b["orig"]):
        return False
    if "next" in a and "next" in b:
        return a["stock"] == b["stock"]
    return a["asm"] == b["asm"] and "{" not in a["asm"]


def boot_len(m):
    return getattr(m, "RAM_BOOT", 0)


def compile_mod(m, tmp, hw_aprs=False):
    objs = []
    gen = Path(tmp) / ("gen_" + m.NAME)                 # mod.prebuild(gen) may write generated headers here
    gen.mkdir(exist_ok=True)
    if hasattr(m, "prebuild"):
        m.prebuild(gen)
    for src in m.SOURCES:
        o = Path(tmp) / (m.NAME + "_" + Path(src).stem + ".o")
        subprocess.run([hcfg.clang(), *CFLAGS, "-I", str(MODS), "-I", str(gen), "-DMOD_RAM_SIZE=%du" % m.RAM,
                        "-DMOD_BOOT_RAM_SIZE=%du" % boot_len(m), "-DHW_APRS=%d" % hw_aprs, "-c", str(m.DIR / src), "-o", str(o)], check=True)
        objs.append(o)
    if len(objs) != 1:
        raise SystemExit("%s: one source file per mod for now (elflink links a single object)" % m.NAME)
    return objs[0].read_bytes()


def main():
    args = sys.argv[1:]
    model, hw = "uv", None
    left_out = []
    while args[:1] and args[0] in ("--model", "--hw-aprs", "--no-hw-aprs", *("--no-" + d for d in DEFAULT_MODS)):
        if args[0][5:] in DEFAULT_MODS:
            left_out.append(args[0][5:])
            args = args[1:]
        elif args[0] == "--model" and len(args) >= 2:
            model, args = args[1], args[2:]
        else:
            hw, args = args[0] == "--hw-aprs", args[1:]
    hw_default = model == "uvii"            # every D878UVII has the APRS board
    hw_aprs = hw_default if hw is None else hw
    if args == ["--list"]:
        for d in sorted(MODS.iterdir()):
            if (d / "mod.py").exists():
                m = load_mod(d.name)
                print("%-12s v%-3d RAM %5d  boot %4d  %s" % (m.NAME, m.VERSION, m.RAM, boot_len(m),
                                                            (m.__doc__ or "").strip().splitlines()[0]))
        return
    if not args or any(a.startswith("-") for a in args) or len(set(args)) != len(args):
        sys.exit(__doc__)
    if set(args) & set(left_out):
        sys.exit("%s: both named and left out" % ", ".join(sorted(set(args) & set(left_out))))
    named = [a for a in args if a not in DEFAULT_MODS] or args
    args = args + [d for d in DEFAULT_MODS if d not in args and d not in left_out]
    if len(args) > MAX_MODS:
        sys.exit("at most %d mods" % MAX_MODS)

    M = MODEL.get(model)
    stock = M.image
    stem = hcfg.MODELS[model]["stem"]
    bp = baseline_path(model)
    if not bp.exists():
        sys.exit("missing baseline %s: run patches/mkpatch_bandunlock.py %s, then patches/mkpatch_debug.py %s"
                 % (bp, model, model))
    base = bp.read_bytes()
    if model in BASELINE_SHA:
        if sha(base) != BASELINE_SHA[model]:
            sys.exit("baseline mismatch: %s\nRun patches/mkpatch_bandunlock.py %s, then patches/mkpatch_debug.py %s.%s"
                     % (bp, model, model, hcfg.clang_hint()))
    IMG_END = BASE + len(stock)
    RAM0 = M.sp
    assert len(base) == len(stock) and IMG_END <= AREA
    fw = firmware_symbols(model)
    mods = [load_mod(a) for a in args]
    for m in mods:                                   # hook sites: UV in mod.py, this model's from here on
        if hw_aprs and getattr(m, "HW_APRS_REFUSE", None):
            sys.exit("%s: %s" % (m.NAME, m.HW_APRS_REFUSE))
        if hw_aprs:
            m.RAM = getattr(m, "RAM_HW_APRS", m.RAM)
        hooks = []
        for h in m.HOOKS:
            if hw_aprs and h.get("sw_aprs"):
                continue
            h = dict(h)
            try:
                h["site"], orig = M.port(h["site"], bytes.fromhex(h["orig"]))
            except MODEL.Untranslatable as e:
                sys.exit("%s: hook %#x: %s" % (m.NAME, h["site"], e))
            h["orig"] = orig.hex()
            hooks.append(h)
        m.HOOKS = hooks

    owner = {}                                       # hook conflicts first: clearest error for either/or mods
    for m in mods:
        for h in m.HOOKS:
            for a in range(h["site"], h["site"] + len(bytes.fromhex(h["orig"]))):
                if a in owner and owner[a][0] != m.NAME and not can_share(owner[a][1], h):
                    sys.exit("%s and %s both hook %#x: they are either/or" % (owner[a][0], m.NAME, h["site"]))
                owner[a] = (m.NAME, h)

    img = bytearray(base) + b"\xFF" * (AREA_END - IMG_END)
    o = lambda a: a - BASE
    boot0, boot_end = M.tr(BOOT0), M.tr(BOOT_END)
    code, ram, boot = CODE0, RAM0, boot0
    layout, claimed = [], {}
    chain = {}                                       # site -> the handler the site currently branches to
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    with tempfile.TemporaryDirectory(prefix="modbuild_", dir=hcfg.OUT) as tmp:
        for m in mods:
            ram = (ram + 7) & ~7
            m_ram, m_ram_end = ram, ram + m.RAM
            if m_ram_end > RAM_END:
                sys.exit("%s: RAM %d doesn't fit (pool ends %#x, slice would end %#x)" % (m.NAME, m.RAM, RAM_END, m_ram_end))
            boot = (boot + 7) & ~7
            m_boot, m_boot_end = boot, boot + boot_len(m)
            if m_boot_end > boot_end:
                sys.exit("%s: boot RAM %d doesn't fit (pool ends %#x, slice would end %#x)" % (m.NAME, boot_len(m), boot_end, m_boot_end))
            ext = dict(fw)
            ext.update(MOD_RAM=(m_ram, False), MOD_RAM_END=(m_ram_end, False),
                       MOD_BOOT_RAM=(m_boot, False), MOD_BOOT_RAM_END=(m_boot_end, False))
            links = []                               # (fallback address, previous mod's handler or None)
            for h in m.HOOKS:
                if "next" in h:
                    prev, fallback = chain.get(h["site"]), fw[h["stock"]][0]
                    ext[h["next"]] = (prev or fallback, True)
                    links.append((prev, fallback))
            try:
                blob, syms = elflink.link(compile_mod(m, tmp, hw_aprs), code, ext)
            except elflink.LinkError as e:
                sys.exit("%s: link: %s" % (m.NAME, e))
            if code + len(blob) > AREA_END:
                sys.exit("%s: code doesn't fit in the mod area" % m.NAME)
            img[o(code):o(code) + len(blob)] = blob
            for h in m.HOOKS:
                site, orig = h["site"], bytes.fromhex(h["orig"])
                rng = range(site, site + len(orig))
                if site not in claimed:
                    assert img[o(site):o(site) + len(orig)] == orig, "%s: hook %#x: image bytes differ from orig" % (m.NAME, site)
                assert stock[o(site):o(site) + len(orig)] == orig, "%s: hook %#x overlaps a baseline patch" % (m.NAME, site)
                for a in rng:
                    claimed[a] = m.NAME
                if "next" in h:
                    handler = h["asm"].split("{")[1].split("}")[0]
                    chain[site] = syms[handler]
                rep, _ = ks.asm(h["asm"].format(**{k: "%#x" % (v & ~1) for k, v in syms.items()}), site)
                rep = bytes(rep)
                assert len(rep) == len(orig), "%s: hook %#x: replacement %d bytes, orig %d" % (m.NAME, site, len(rep), len(orig))
                img[o(site):o(site) + len(rep)] = rep
            layout.append(dict(name=m.NAME, version=m.VERSION, code=code, code_len=len(blob),
                               ram=m_ram, ram_len=m.RAM, boot_ram=m_boot, boot_len=boot_len(m),
                               syms=syms, mod=m, links=links))
            print("%-12s code %#x +%-5d RAM %#x +%-5d%s hooks %s" % (m.NAME, code, len(blob), m_ram, m.RAM,
                  " boot %#x +%d" % (m_boot, boot_len(m)) if boot_len(m) else "",
                  " ".join("%#x" % h["site"] for h in m.HOOKS)))
            if m_ram_end > hcfg.SCRATCH:
                print("  note: RAM up to %#x overlaps the SCT tools' scratch (hcfg.SCRATCH %#x): don't use them with this image"
                      % (m_ram_end, hcfg.SCRATCH))
            code = (code + len(blob) + 15) & ~15
            ram, boot = m_ram_end, m_boot_end

    hdr = MAGIC + struct.pack("<HHI", FORMAT, len(layout), AREA_END)
    for L in layout:
        hdr += L["name"].encode().ljust(12, b"\0") + struct.pack("<HHIIII", L["version"], L["boot_len"], L["code"], L["code_len"], L["ram"], L["ram_len"])
    assert AREA + len(hdr) <= CODE0
    img[o(AREA):o(AREA) + len(hdr)] = hdr

    fwaddr = {k: v[0] for k, v in fw.items()}
    for L in layout:
        e = modemu.Emu(img)
        for prev, fallback in L["links"]:            # bypass the mods further down our chains
            if prev:
                e.redirect(prev, fallback)
        L["model"], L["hw_aprs"] = model, hw_aprs
        r = L["mod"].test(e, L, fwaddr)
        print("%-12s emulation OK: %s" % (L["name"], r))

    tag = "" if hw_aprs == hw_default else ("_hwaprs" if hw_aprs else "_swaprs")
    tag += "".join("_no" + d for d in DEFAULT_MODS if d in left_out)
    out = hcfg.OUT / ("%s%s_base+" % (stem.rsplit("_", 1)[0], tag) + "+".join(named))
    out.mkdir(parents=True, exist_ok=True)
    binname = out.name + ".bin"
    (out / binname).write_bytes(img)
    (out / (stem + ".CDD")).write_bytes(img)
    cdi = bytearray(hcfg.fw_path(model, "CDI").read_bytes())
    spi = bytearray(hcfg.fw_path(model, "spi").read_bytes())
    assert struct.unpack_from("<II", cdi, 256) == (BASE, len(stock)) and struct.unpack_from("<I", spi, 6)[0] == len(stock)
    struct.pack_into("<I", cdi, 260, len(img))
    struct.pack_into("<I", spi, 6, len(img))
    (out / (stem + ".CDI")).write_bytes(cdi)
    (out / (stem + ".spi")).write_bytes(spi)
    with open(out / "mods.map", "w") as f:
        for L in layout:
            f.write("# %s v%d code %#x+%d ram %#x+%d boot %#x+%d\n" % (L["name"], L["version"], L["code"], L["code_len"],
                                                                    L["ram"], L["ram_len"], L["boot_ram"], L["boot_len"]))
            for k, v in sorted(L["syms"].items(), key=lambda kv: kv[1]):
                f.write("%08x %s\n" % (v, k))
    print("wrote %s  sha256 %s  (%d bytes, image extended by %d)" % (out / binname, sha(img), len(img), len(img) - len(stock)))


if __name__ == "__main__":
    main()
