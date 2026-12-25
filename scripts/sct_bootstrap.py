#!/usr/bin/env python3
"""Build the Ghidra project of the SCT3258 baseband firmware (scripts/sct bootstrap [IMG.hex]).

Decrypts the update image (tools/sct_fwunpack.py), compiles the ZSP400 processor module (ghidra_zsp/) and
makes one program per memory state in tools/hcfg.py SCT_PROGS, in work/ghidra_sct: code in the default space
(word addresses, "0834"), data memory as "data:2192", peripherals data:f800-ffff. Then a sweep finds the
functions (call targets, movl/movh+call pairs, code after a ret), Ghidra analyses, and annotations/sct3258/
is applied. Refuses to overwrite an existing project."""
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import hcfg  # noqa: E402

GHIDRA = Path(os.environ.get("GHIDRA_INSTALL_DIR", Path.home() / "opt/ghidra_12.1.4_PUBLIC"))
MODULE = ROOT / "ghidra_zsp"
PROJ = ROOT / "work/ghidra_sct"
MMIO = 0xF800
CALL_REG = 0xA700
# boot: words after a return that are not code (alignment filler, leftovers of the replaced stock loader)
BOOT_DATA = [(0xF968, 0xF96B), (0xFB18, 0xFB1B), (0xFB99, 0xFB9B), (0xFBEF, 0xFBFF), (0xFF5E, 0xFF5F)]
lock = threading.Lock()


def images(hexfile):
    """-> {prog: (imem, dmem, [code ranges])}, words"""
    import sct_fwunpack as fw
    recs = {s[0]: s[1] for s in fw.streams(fw.load(hexfile))}
    ldr = fw.loader_words(hcfg.fw_path("uv"))
    out = {}
    for prog, d in hcfg.SCT_PROGS.items():
        im, dm, used = [0] * 65536, [0] * 65536, bytearray(65536)

        def put(a, words):
            for i, w in enumerate(words):
                im[a + i], used[a + i] = w, 1
        if prog == "boot":
            put(0xF800, ldr)
        for s in d["streams"] or ["main"]:
            for c, a, w in recs[s]:
                boot = c == 0xA888          # replaces parts of the running loader
                if c >> 8 == 0xA8 and boot == (prog == "boot"):
                    put(a, w)
                elif c >> 8 == 0xA7 and (prog != "boot" or a == 0x7E00):
                    dm[a:a + len(w)] = w
        rs, i = [], 0
        while i < 65536:
            if used[i]:
                j = i
                while j < 65536 and used[j]:
                    j += 1
                rs.append((i, j - 1))
                i = j
            else:
                i += 1
        out[prog] = im, dm, rs
    return out


def sx(v, n):
    return v - (1 << n) if v >> (n - 1) & 1 else v


def scan(im, rs):
    """Constant tracking in address order (state dropped at branch targets, r4-r6 r13 after a call).
    -> (certain function starts, probable ones: first code after a return + padding,
        references [(from, to, kind)], kind R W = data access, D = data address loaded, C = call)
    Ghidra's own constant propagation mixes up the code and data spaces here and misses `call rX`."""
    inside = bytearray(65536)
    for lo, hi in rs:
        inside[lo:hi + 1] = b"\1" * (hi + 1 - lo)
    label = set()
    for lo, hi in rs:
        for a in range(lo, hi + 1):
            w = im[a]
            if w >> 12 == 0:
                label.add(a + sx(w & 0xFFF, 12) & 0xFFFF)
            elif w >> 12 == 4:
                label.add(a + sx(w & 0xFF, 8) & 0xFFFF)
    step = {8: 2, 9: 1, 10: 2, 11: -2, 14: -2, 15: -1}
    sure, maybe, refs = set(), set(), []
    for lo, hi in rs:
        reg, half = {}, {}                  # value; halves loaded so far
        for a in range(lo, hi + 1):
            w = im[a]
            if a in label:
                reg, half = {}, {}
            h, o, ra, rb = w >> 12, w >> 8 & 15, w >> 4 & 15, w & 15
            if h == 1:
                t = a + 2 * sx(w & 0xFFF, 12) & 0xFFFF
                if inside[t]:
                    sure.add(t)
            elif h in (2, 3):
                k = half.setdefault(o, {})
                k[h] = w & 255
                if len(k) == 2:
                    reg[o] = k[3] << 8 | k[2]
                    if 0x160 <= reg[o] < MMIO and im[a + 1] & 0xFFF0 != CALL_REG | o << 4:
                        refs.append((a, reg[o], "D"))
                else:
                    reg.pop(o, None)
                continue
            elif h in (6, 7):
                if rb in reg and rb != 12:
                    off = sx(o, 3) if o < 8 else 0
                    if o not in (12, 13):
                        refs.append((a, reg[rb] + off & 0xFFFF, "RW"[h == 6]))
                    if o in step:
                        reg[rb] = reg[rb] + step[o] & 0xFFFF
                    elif o == 13:
                        reg.pop(rb)
                if h == 7:
                    for r in (ra & 14, ra | 1) if o in (8, 11) else (ra,):
                        reg.pop(r, None)
            elif w & 0xFF0F == CALL_REG:
                if ra in reg and inside[reg[ra]]:
                    sure.add(reg[ra])
                    refs.append((a, reg[ra], "C"))
            elif h == 10 and o == 0 and ra in reg:
                reg[ra] = reg[ra] + sx(rb, 4) & 0xFFFF
            elif h == 10 and o == 6:
                reg[ra] = sx(rb, 4) & 0xFFFF
            elif w >> 8 == 0xBC:
                if rb in reg:
                    reg[ra] = reg[rb]
                else:
                    reg.pop(ra, None)
            elif w >> 9 == 0x5C:
                reg.pop(rb, None)
            elif h == 8 and o != 1 or h == 10 and o in (2, 3, 4, 5, 8, 9, 10):
                reg.pop(ra, None)
            elif h in (9, 11) and w >> 8 not in (0x91, 0xB1) and w >> 9 != 0x5D or h == 12 and o == 0:
                reg.pop(ra & 14, None)
                reg.pop(ra | 1, None)
            elif h in (5, 14):
                for r in (2, 3) if o & 8 else (0, 1):
                    reg.pop(r, None)
            if h == 1 or w & 0xFF0F == CALL_REG:
                for r in (4, 5, 6, 13):
                    reg.pop(r, None)
            half = {r: k for r, k in half.items() if r in reg or len(k) == 1}
            if w in (0xBF01, 0xBF02) or w >> 9 == 0x5D and w >> 4 & 31 == 16:
                reg, half = {}, {}
                b = a + 1
                while b <= hi and im[b] >> 8 == 0xCF:
                    b += 1
                if b <= hi:
                    maybe.add(b)
    return sure, maybe - sure, [r for r in refs if r[2] != "D" or r[1] not in sure]


def const_jumps(im, rs):
    """mov %cpc,rX right after rX was built with movl/movh -> {address: target}"""
    out = {}
    for lo, hi in rs:
        for a in range(lo + 2, hi + 1):
            r = im[a] & 15
            if im[a] & 0xFFF0 == 0xBB00 and {im[a - 1] >> 8, im[a - 2] >> 8} == {0x20 | r, 0x30 | r}:
                l, h = sorted((im[a - 1], im[a - 2]))
                out[a] = (h & 255) << 8 | l & 255
    return out


def main():
    hexfile = sys.argv[1] if len(sys.argv) > 1 else next(iter(sorted((ROOT / "vendor/sct3258").glob("*05NJ.hex"))), None)
    if not hexfile:
        sys.exit("give the SCT3258TD_UpdateFlash_v2_01_05NJ.hex path (vendor file, never committed)")
    if (PROJ / "sct.gpr").exists():
        sys.exit("%s exists; remove it or keep using it" % (PROJ / "sct.gpr"))
    PROJ.mkdir(parents=True, exist_ok=True)
    imgs = images(hexfile)
    r = subprocess.run([GHIDRA / "support/sleigh", MODULE / "data/languages/zsp400.slaspec"], capture_output=True, text=True)
    if "ERROR" in r.stdout + r.stderr or r.returncode:
        sys.exit(r.stdout + r.stderr)
    os.environ["GHIDRA_INSTALL_DIR"] = str(GHIDRA)
    import pyghidra
    ln = pyghidra.HeadlessPyGhidraLauncher(install_dir=GHIDRA)
    ln.add_vmargs("-Dghidra.external.modules=%s" % MODULE)
    ln.start()
    from ghidra.app.cmd.disassemble import DisassembleCommand
    from ghidra.app.cmd.function import CreateFunctionCmd
    from ghidra.app.plugin.core.analysis import AutoAnalysisManager
    from ghidra.program.database import ProgramDB
    from ghidra.program.model.address import AddressSet
    from ghidra.program.model.lang import LanguageID
    from ghidra.program.model.listing import CommentType, FlowOverride
    from ghidra.program.model.symbol import RefType, SourceType
    from ghidra.program.util import DefaultLanguageService, GhidraProgramUtilities
    from ghidra.util.task import TaskMonitor
    from java.io import ByteArrayInputStream
    mon = TaskMonitor.DUMMY
    lang = DefaultLanguageService.getLanguageService().getLanguage(LanguageID("ZSP400:LE:16:default"))
    project = pyghidra.open_project(str(PROJ), "sct", create=True)
    REF = {"R": RefType.READ, "W": RefType.WRITE, "D": RefType.DATA, "C": RefType.COMPUTED_CALL}

    def build(prog):
        im, dm, rs = imgs[prog]
        P = ProgramDB(prog, lang, lang.getDefaultCompilerSpec(), project)
        tx = P.startTransaction("bootstrap")
        mem, fm, st, L = P.getMemory(), P.getFunctionManager(), P.getSymbolTable(), P.getListing()
        A = lambda a: P.getAddressFactory().getAddress("0x%04x" % a)
        D = lambda a: P.getAddressFactory().getAddress("data:%04x" % a)
        raw = lambda ws: b"".join(w.to_bytes(2, "little") for w in ws)

        def block(name, at, ws, perm):
            b = mem.createInitializedBlock(name, at, ByteArrayInputStream(raw(ws)), 2 * len(ws), mon, False)
            b.setPermissions(*perm)
        for lo, hi in rs:
            block("code_%04x" % lo, A(lo), im[lo:hi + 1], (True, False, True))
        block("data", D(0), dm[:MMIO], (True, True, False))
        b = mem.createUninitializedBlock("mmio", D(MMIO), 2 * (0x10000 - MMIO), False)
        b.setPermissions(True, True, False)
        b.setVolatile(True)

        def func(a, name=None):
            if L.getInstructionAt(A(a)) is None:
                DisassembleCommand(A(a), None, True).applyTo(P, mon)
            f = fm.getFunctionAt(A(a))
            if f is None and L.getInstructionAt(A(a)) is not None:
                CreateFunctionCmd(A(a)).applyTo(P, mon)
                f = fm.getFunctionAt(A(a))
            if f is not None and name:
                f.setName(name, SourceType.USER_DEFINED)
            return f
        names = {}
        for src in {prog, hcfg.SCT_PROGS[prog]["base"] or prog}:
            p = hcfg.SCT_ANNOT / src / "names.txt"
            for line in p.read_text().splitlines() if p.exists() else ():
                f = line.split("#")[0].split()
                if f and hcfg.sct_owner(prog, "code", int(f[0], 16)) == src:
                    names[int(f[0], 16)] = f[1]
        sure, maybe, refs = scan(im, rs)
        if prog == "boot":
            sure.add(0xF800)
            maybe = {a for a in maybe if not any(lo <= a <= hi for lo, hi in BOOT_DATA)}
        elif rs[0][0] == 0:
            sure |= {a for a in range(0, 0x88, 8) if im[a] >> 8 != 0xCF} | {0x0800}
        for a in sorted(sure | set(names)):
            func(a)
        for a, t in const_jumps(im, rs).items():
            DisassembleCommand(A(a), None, True).applyTo(P, mon)
            ins = L.getInstructionAt(A(a))
            if ins is not None:
                ins.setFlowOverride(FlowOverride.BRANCH)
                P.getReferenceManager().addMemoryReference(ins.getMinAddress(), A(t), RefType.UNCONDITIONAL_JUMP,
                                                          SourceType.USER_DEFINED, 0)
                func(t)
        am = AutoAnalysisManager.getAnalysisManager(P)
        am.initializeOptions()
        opts = P.getOptions("Analyzers")
        for n in list(opts.getOptionNames()):
            if str(n) == "Basic Constant Reference Analyzer":
                opts.setBoolean(n, False)
        am.reAnalyzeAll(None)
        am.startAnalysis(mon)
        for a in sorted(maybe):
            if L.getInstructionContaining(A(a)) is None:
                func(a)
        am.startAnalysis(mon)
        bad = [("%04x" % a, n) for a, n in names.items() if func(a, n) is None]
        for src in {prog, hcfg.SCT_PROGS[prog]["base"] or prog}:
            for kind in ("globals", "comments"):
                p = hcfg.SCT_ANNOT / src / (kind + ".txt")
                for line in p.read_text().splitlines() if p.exists() else ():
                    if kind == "globals":
                        f = line.split("#")[0].split()
                        if f and hcfg.sct_owner(prog, "data", int(f[0], 16)) == src:
                            st.createLabel(D(int(f[0], 16)), f[1], SourceType.USER_DEFINED).setPrimary()
                    elif line.strip() and not line.startswith("#"):
                        a, t, text = line.split(" ", 2)
                        sp = "data" if a.startswith("data:") else "code"
                        n = int(a.split(":")[-1], 16)
                        if hcfg.sct_owner(prog, sp, n) == src:
                            L.setComment((D if sp == "data" else A)(n), getattr(CommentType, t), text.replace("\\n", "\n"))
        rm = P.getReferenceManager()
        for a, t, k in refs:
            ins = L.getInstructionAt(A(a))
            if ins is not None:
                rm.addMemoryReference(ins.getMinAddress(), A(t) if k == "C" else D(t), REF[k], SourceType.ANALYSIS, 0)
        GhidraProgramUtilities.markProgramAnalyzed(P)
        cov = AddressSet()
        for f in fm.getFunctions(True):
            cov.add(f.getBody())
        words = sum(hi - lo + 1 for lo, hi in rs)
        pad = sum(im[a] >> 8 == 0xCF for lo, hi in rs for a in range(lo, hi + 1))
        P.endTransaction(tx, True)
        with lock:
            project.getProjectData().getRootFolder().createFile(prog, P, mon)
        print("%-5s %5d functions, %d named, %d of %d words in functions (%d are padding)%s" % (
            prog, fm.getFunctionCount(), len(names), cov.getNumAddresses() // 2, words, pad,
            "; FAILED names: %s" % bad if bad else ""), flush=True)
        P.release(project)
    with ThreadPoolExecutor(len(imgs)) as ex:
        list(ex.map(build, imgs))
    project.close()
    print("project ready: %s  (start the API with scripts/sct start)" % PROJ)


main()
