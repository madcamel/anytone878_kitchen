"""Shared paths and constants for the D878UV firmware harness.

Every tool imports this instead of hard-coding locations. Overrides via environment:
  D878_ROOT      repo root (default: parent of tools/)
  D878_FW_DIR    directory holding the stock firmware files (default: <root>/firmware)
  D878_API       base URL of scripts/ghidra_serve.py's API (default: http://127.0.0.1:8081/)
  D878_PORT      radio serial port (default: /dev/ttyACM0)
  D878_CLANG     compiler for the radio code (default: clang-14 if installed, else clang)
  D878_SCT       RE tools work on this SCT3258 baseband program (main voc fac alt boot) instead of the
                 MCU firmware; normally set by scripts/sct
  D878_SCT_API   base URL of the baseband project's API (default: http://127.0.0.1:8083/)
  GHIDRA_INSTALL_DIR  Ghidra install (default: <root>/vendor/ghidra, from scripts/get_ghidra.sh)
"""
import os
from pathlib import Path

ROOT = Path(os.environ.get("D878_ROOT", Path(__file__).resolve().parent.parent))
FW_DIR = Path(os.environ.get("D878_FW_DIR", ROOT / "firmware"))
OUT = ROOT / "out"
WORK = ROOT / "work"
CACHE = WORK / "cache"              # decompile cache (tools/dump.py), menu map (tools/menumap.py)
GHIDRA = Path(os.environ.get("GHIDRA_INSTALL_DIR", ROOT / "vendor/ghidra"))
ANNOT = ROOT / "annotations"        # names.txt / globals.txt: the shared RE knowledge
API = os.environ.get("D878_API", "http://127.0.0.1:8081/")
PORT = os.environ.get("D878_PORT", "/dev/ttyACM0")

# SCT3258 baseband programs (docs/sct3258/README.md): what the DSP's memory holds in each state. `base` is the
# program whose resident code and data it shares; `code`/`data` are the word ranges an overlay replaces.
# An annotation belongs to the program that owns its address and shows up in every program sharing it.
# Everything (project, annotations, addresses in docs and tools) describes baseband version SCT_VER. The project
# directory and the port carry the version so a project of another version is never mixed up with it.
SCT_VER = "07BA"
SCT_PROJ = WORK / ("ghidra_sct_" + SCT_VER)
SCT_ALL = [(0, 0xffff)]
SCT_PROGS = {
    # ovl_f71000 (code f800-fb0f) is loaded by the first VOCODER_SEL and nothing overwrites it: part of main
    "main": dict(base=None, code=SCT_ALL, data=SCT_ALL, streams=["main", "ovl_f71000"]),
    "voc": dict(base="main", code=[(0x8350, 0xf7db)], data=[(0x4348, 0x5457)], streams=["main", "ovl_f71000", "ovl_fb8000"]),
    "fac": dict(base="main", code=[(0xcd50, 0xf7db)], data=[], streams=["main", "ovl_f71000", "ovl_fac000"]),
    "alt": dict(base=None, code=SCT_ALL, data=SCT_ALL, streams=["alt"]),
    "boot": dict(base=None, code=SCT_ALL, data=SCT_ALL, streams=[]),
}
SCT_ANNOT = ANNOT / "sct3258"
SCT = os.environ.get("D878_SCT", "")
if SCT:
    if SCT not in SCT_PROGS:
        raise SystemExit("D878_SCT=%s: use one of %s" % (SCT, " ".join(SCT_PROGS)))
    API = os.environ.get("D878_SCT_API", "http://127.0.0.1:8083/")


def sct_owner(prog, space, a):
    """Program whose annotation files hold word address `a` (space 'code' or 'data') as seen from `prog`."""
    d = SCT_PROGS[prog]
    if d["base"] and not any(lo <= a <= hi for lo, hi in d[space]):
        return sct_owner(d["base"], space, a)
    return prog


def annot_path(kind, space="code", a=None):
    """annotations file `kind` (names, globals, comments) for the current target."""
    if not SCT:
        return ANNOT / (kind + ".txt")
    return SCT_ANNOT / (SCT if a is None else sct_owner(SCT, space, a)) / (kind + ".txt")


def annot_lock():
    """Hold while reading and rewriting annotation files, so parallel sessions don't lose lines."""
    import fcntl
    WORK.mkdir(exist_ok=True)
    f = open(WORK / "annotations.lock", "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def in_data(a):
    """Is this API address string a RAM or peripheral address? -> int or None"""
    if SCT:
        return int(a[5:], 16) if a.startswith("data:") else None
    try:
        v = int(a, 16)
    except ValueError:                  # stack/register refs, e.g. "Stack[-0x1c]"
        return None
    return v if 0x20000000 <= v < 0x20020000 or 0x40000000 <= v < 0x60000000 else None

CLANG_VERSION = 14                  # the pinned image hashes were made with it; other versions generate different code


def clang():
    """The compiler for everything that ends up in the radio: $D878_CLANG, else clang-14, else clang."""
    import shutil
    return os.environ.get("D878_CLANG") or shutil.which("clang-%d" % CLANG_VERSION) or "clang"


def clang_hint():
    """For hash mismatch messages: '' if clang() is the right version, else what to do about it."""
    import re
    import subprocess
    try:
        v = subprocess.run([clang(), "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    except (OSError, IndexError):
        v = "not found"
    if re.search(r"version %d\." % CLANG_VERSION, v):
        return ""
    return ("\nThe compiler is the likely cause: %s is \"%s\", but the hashes need clang %d. Install clang-%d or set D878_CLANG."
            % (clang(), v, CLANG_VERSION, CLANG_VERSION))


BASE = 0x08004000                   # app load address (16 KB bootloader below, not in the update file)
CODE_END = 0x080A0000               # code below, strings/menus/tables above

# Stock images the harness is built against. The Ghidra project, all addresses in annotations/,
# and every patch target this exact file; tools refuse anything else. `url` = the distributor's package,
# `page` = where it is linked from (both can change; scripts/get_firmware.py checks the hashes).
_BC = "https://support.bridgecomsystems.com/"
MODELS = {
    "uv": dict(stem="D878UV_V4.00_20250725",
               url=_BC + "hubfs/Tech%20(AnyTone)/AT-D878UV/D878UV%20V4.00%20official%20release%20250815.zip",
               page=_BC + "anytone-878-v1-model-cps-firmware-downloads",
               sha256={"CDD": "aae150dc3ff7f64c5c1f3a64abc7d91a59438635d7cb946e7aec68011dad4b55",
                       "CDI": "8af519a75446992e19f3cdca5f44df03a9e2837654571816238753e99fc2c11a",
                       "spi": "13926fbc6a254af09515719f4d88b3ec47f01c901545589fd0367728cba4118f"}),
    "uvii": dict(stem="D878UVII_V4.00_20250725",
                 url=_BC + "hubfs/Tech%20(AnyTone)/AT-D878UVII/D878UVII%20PLUS%20V4.00%20official%20release%20250815.zip",
                 page=_BC + "anytone-878-v2-model-cps-firmware-downloads",
                 sha256={"CDD": "8f840cfcfc1bb9acab65429ced211481eeb80079725ec46cf225afce071afeeb",
                         "CDI": "1c3656463d24ed165e0617d77c97479f462b443b2ff30e28b41df3a1f4679abe",
                         "spi": "0f815683ad6594f2ebc1b7c655ee9a94cafe1c2ac07c92bf5af5e6687e79aaac"}),
}

# SCT3258 baseband updates for the D878UV, newest last (tools/sct_flash.py writes only these). BridgeCom's V4.00
# change log pairs the radio firmware with 07BA. annotations/sct3258 describes 07BA; no download is known for 05NJ.
SCT_FW = {
    "05NJ": dict(file="SCT3258TD_UpdateFlash_v2_01_05NJ.hex",
                 sha256="520610a0b28f170087e26cea5bb78703c73a8b58651d4769cd735b8ae47f7078"),
    "07BA": dict(file="SCT3258TD_UpdateFlash_V2_01_07BA.hex",
                 url="https://cdn.shopify.com/s/files/1/0833/9095/files/Base_Band_IC_3258_update.zip",
                 page=MODELS["uv"]["page"],
                 sha256="64c540d7771f70d084b099efff687f0edc3ae75efea2a22c5ed9e7b9c8c49e80"),
}
SCT_FW_CURRENT = "07BA"

# 512 bytes of radio RAM for what the SCT tools and watchdog.py send: the top of the mod RAM pool, above the mods
# (modbuild.py says so if a build reaches it).
SCRATCH = 0x20017E00


def sct_fw_path(ver=SCT_FW_CURRENT):
    return FW_DIR / SCT_FW[ver]["file"]


def fw_path(model="uv", ext="CDD"):
    return FW_DIR / ("%s.%s" % (MODELS[model]["stem"], ext))


def load_fw(model="uv"):
    """Stock .CDD bytes, hash-checked. Run scripts/get_firmware.py first."""
    import hashlib
    p = fw_path(model)
    if not p.exists():
        raise SystemExit("missing %s: run scripts/get_firmware.py --download, or give it the vendor zip or dir" % p)
    b = p.read_bytes()
    if hashlib.sha256(b).hexdigest() != MODELS[model]["sha256"]["CDD"]:
        raise SystemExit("%s is not the expected stock image (sha256 mismatch)" % p)
    return b
