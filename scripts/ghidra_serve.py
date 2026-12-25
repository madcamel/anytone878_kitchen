#!/usr/bin/env python3
"""Serve the analyzed Ghidra project headlessly. Run via scripts/ghidractl, not directly.

Harness API (all tools use this), default http://127.0.0.1:8081/ :
  GET  /program_info
  GET  /functions?offset=&limit=           {items:[{name,address}], total, has_more}
  GET  /function?address=                  function containing address
  GET  /function_bodies?offset=&limit=     {items:[{name,address,ranges:[[start,end],...]}]}
  GET  /xrefs_to?address=&limit=           {items:[{from_address,type,from_function}]}
  GET  /xrefs_from?address=&limit=
  GET  /decompile?address=                 {name,address,code}  (uses the program's decompiler options)
  GET  /disassemble?address=               {items:[{address,bytes,text}]}
  POST /rename_function  address=&new_name=
  POST /set_global  address=&name=[&type=]   label + data type (u8 u16 u32 ptr, T[N], - = label only);
                                           other labels at that address are removed (globals.txt is truth)
  POST /apply_globals [path=]              re-apply every line of annotations/globals.txt, live
  POST /set_comment  address=&text= [&type=PRE]   (EOL PRE POST PLATE REPEATABLE; empty text removes)
  xrefs_from items also carry to_symbol (primary symbol at the target, or null).
Every endpoint takes program=<name>: one of the --program files, by file name; default the first one.
In the SCT3258 project (scripts/sct) an address outside the default space is written "data:1234", and a
rename/set_global/set_comment is made in every program that shares the address (tools/hcfg.py SCT_PROGS).
Responses are {"success": true, "data": ...} or {"success": false, "error": "..."}.

Optional: if the GhidraMCP extension (LaurieWired, 2.x, with HeadlessBackend) is installed in
Ghidra, its backend is also started on --mcp-port (8080) for the `ghidra` MCP server in .mcp.json.
Nothing in the harness depends on it. Note its decompiler ignores program options, so it shows
RAM globals as *PTR_name_08xxxxxx; the harness /decompile shows them by name.

Saves every SAVE_EVERY seconds when changed, and on SIGTERM/SIGINT. Ghidra project APIs stay on
the main thread (the one that started the JVM); HTTP threads only read/edit the program.
"""
import argparse
import fcntl
import json
import logging
import os
import queue
import signal
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GHIDRA = Path(os.environ.get("GHIDRA_INSTALL_DIR", Path.home() / "opt/ghidra_12.1.4_PUBLIC"))
SAVE_EVERY = 120
DECOMPILERS = 4

ap = argparse.ArgumentParser()
ap.add_argument("--project-dir", default=str(ROOT / "work/ghidra"))
ap.add_argument("--project-name", default="d878")
ap.add_argument("--program", action="append", help="project path; repeat to serve several")
ap.add_argument("--port", type=int, default=8081)
ap.add_argument("--mcp-port", type=int, default=8080, help="0 = no GhidraMCP backend")
ap.add_argument("--lock", default=str(ROOT / "work/ghidra/serve.flock"))
args = ap.parse_args()
args.program = args.program or ["/D878UV_V4.00.bin"]
sys.path.insert(0, str(ROOT / "tools"))
import hcfg  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ghidra_serve")

# Single instance: a second start exits instead of fighting over the project lock.
lockf = open(args.lock, "w")
try:
    fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    log.error("another ghidra_serve instance holds %s", args.lock)
    sys.exit(1)

stop = False


def on_signal(signum, _frame):
    global stop
    log.info("signal %d: stopping", signum)
    stop = True


signal.signal(signal.SIGTERM, on_signal)
signal.signal(signal.SIGINT, on_signal)

os.environ["GHIDRA_INSTALL_DIR"] = str(GHIDRA)
import pyghidra  # noqa: E402

pyghidra.start(install_dir=GHIDRA, verbose=False)


# Once the JVM runs, a crashed main thread leaves non-daemon Java threads (GhidraMCP backend)
# alive and nothing to handle SIGTERM: ghidractl stop then hangs. Exit hard instead.
def _die(t, v, tb):
    log.critical("startup failed", exc_info=(t, v, tb))
    logging.shutdown()
    os._exit(1)


sys.excepthook = _die
import jpype  # noqa: E402

mcp_jar = GHIDRA / "Ghidra/Extensions/GhidraMCP/lib/GhidraMCP.jar"
if mcp_jar.exists():
    jpype.addClassPath(str(mcp_jar))
from ghidra.util.task import TaskMonitor  # noqa: E402
from ghidra.app.decompiler import DecompInterface, DecompileOptions  # noqa: E402
from ghidra.program.model.listing import CommentType  # noqa: E402
from ghidra.program.model.symbol import SourceType, SymbolType  # noqa: E402
from ghidra.program.model.data import (ArrayDataType, ByteDataType, PointerDataType,  # noqa: E402
                                       UnsignedIntegerDataType, UnsignedShortDataType)

# The JVM installs its own SIGTERM/SIGINT handlers at startup, which exit the process without
# running the save/close below. Re-install ours now that the JVM is up.
signal.signal(signal.SIGTERM, on_signal)
signal.signal(signal.SIGINT, on_signal)

project = pyghidra.open_project(str(Path(args.project_dir).resolve()), args.project_name, create=False)
wlock = threading.Lock()          # program writes + saves


class Prog:
    def __init__(self, path):
        self.program, self.consumer = pyghidra.consume_program(project, path)
        self.name = path.rsplit("/", 1)[-1]
        self.fm = self.program.getFunctionManager()
        self.refm = self.program.getReferenceManager()
        self.listing = self.program.getListing()
        self.af = self.program.getAddressFactory()
        self.decomp_pool = queue.Queue()
        for _ in range(DECOMPILERS):
            di = DecompInterface()
            opts = DecompileOptions()
            opts.grabFromProgram(self.program)     # respect read-only memory etc.
            di.setOptions(opts)
            di.openProgram(self.program)
            self.decomp_pool.put(di)


progs = {}
for path in args.program:
    pr = Prog(path)
    progs[pr.name] = pr
first = next(iter(progs.values()))

mcp = None
if mcp_jar.exists() and args.mcp_port:
    try:
        mcp = jpype.JClass("com.lauriewired.ghidramcp.headless.HeadlessBackend").start(first.program, args.mcp_port)
        log.info("GhidraMCP backend on http://127.0.0.1:%d/", mcp.getPort())
    except Exception as e:  # optional
        log.warning("GhidraMCP backend not started: %s", e)


def sharing(p, a):
    """Programs that show the same thing at address string a: p itself, or the SCT programs sharing it."""
    if p.name not in hcfg.SCT_PROGS:
        return [p]
    space = "data" if a.startswith("data:") else "code"
    n = int(a.split(":")[-1], 16)
    own = hcfg.sct_owner(p.name, space, n)
    return [q for q in progs.values() if q.name in hcfg.SCT_PROGS and hcfg.sct_owner(q.name, space, n) == own]


def addr(p, s):
    a = p.af.getAddress(s if ":" in s or s.lower().startswith("0x") else "0x" + s)
    if a is None:
        raise ValueError("bad address %r" % s)
    return a


def astr(a):
    """Address as the API writes it: no prefix in the default space."""
    s = str(a)
    return s[4:] if s.startswith("ram:") else s


def fdict(f):
    return None if f is None else {"name": str(f.getName()), "address": astr(f.getEntryPoint())}


def ep_program_info(p, q):
    return {"name": str(p.program.getName()), "language": str(p.program.getLanguageID()),
            "functions": p.fm.getFunctionCount(),
            "blocks": [{"name": str(b.getName()), "start": astr(b.getStart()), "end": astr(b.getEnd()),
                        "perm": ("r" if b.isRead() else "-") + ("w" if b.isWrite() else "-")
                        + ("x" if b.isExecute() else "-")}
                       for b in p.program.getMemory().getBlocks()]}


def ep_functions(p, q):
    off, lim = int(q.get("offset", 0)), int(q.get("limit", 500))
    allf = [fdict(f) for f in p.fm.getFunctions(True)]
    return {"items": allf[off:off + lim], "total": len(allf), "offset": off, "has_more": off + lim < len(allf)}


def ranges(f):
    return [[astr(r.getMinAddress()), astr(r.getMaxAddress())] for r in f.getBody().getAddressRanges()]


def ep_function_bodies(p, q):
    off, lim = int(q.get("offset", 0)), int(q.get("limit", 500))
    allf = list(p.fm.getFunctions(True))
    items = [dict(fdict(f), ranges=ranges(f)) for f in allf[off:off + lim]]
    return {"items": items, "total": len(allf), "offset": off, "has_more": off + lim < len(allf)}


def ep_function(p, q):
    f = p.fm.getFunctionContaining(addr(p, q["address"]))
    if f is None:
        raise ValueError("no function at " + q["address"])
    d = fdict(f)
    d.update(body_start=astr(f.getBody().getMinAddress()), body_end=astr(f.getBody().getMaxAddress()),
             body_size=int(f.getBody().getNumAddresses()), signature=str(f.getSignature()))
    return d


def ep_xrefs_to(p, q):
    lim = int(q.get("limit", 500))
    out = []
    for r in p.refm.getReferencesTo(addr(p, q["address"])):
        fa = r.getFromAddress()
        out.append({"from_address": astr(fa), "type": str(r.getReferenceType()),
                    "from_function": fdict(p.fm.getFunctionContaining(fa))})
        if len(out) >= lim:
            break
    return {"items": out}


def ep_xrefs_from(p, q):
    lim = int(q.get("limit", 500))
    a = addr(p, q["address"])
    f = p.fm.getFunctionContaining(a)
    srcs = f.getBody().getAddresses(True) if f else [a]
    out = []
    for s in srcs:
        for r in p.refm.getReferencesFrom(s):
            ta = r.getToAddress()
            sym = p.program.getSymbolTable().getPrimarySymbol(ta)
            out.append({"from_address": astr(s), "to_address": astr(ta), "type": str(r.getReferenceType()),
                        "to_function": fdict(p.fm.getFunctionAt(ta)),
                        "to_symbol": str(sym.getName()) if sym is not None else None})
            if len(out) >= lim:
                return {"items": out}
    return {"items": out}


def ep_decompile(p, q):
    f = p.fm.getFunctionContaining(addr(p, q["address"]))
    if f is None:
        raise ValueError("no function at " + q["address"])
    di = p.decomp_pool.get()
    try:
        r = di.decompileFunction(f, 60, TaskMonitor.DUMMY)
    finally:
        p.decomp_pool.put(di)
    if r is None or not r.decompileCompleted():
        raise ValueError("decompile failed: %s" % (r.getErrorMessage() if r else "no result"))
    return {"name": str(f.getName()), "address": astr(f.getEntryPoint()),
            "code": str(r.getDecompiledFunction().getC())}


def ep_disassemble(p, q):
    f = p.fm.getFunctionContaining(addr(p, q["address"]))
    if f is None:
        raise ValueError("no function at " + q["address"])
    out = []
    for ins in p.listing.getInstructions(f.getBody(), True):
        out.append({"address": astr(ins.getAddress()),
                    "bytes": bytes(b & 0xff for b in ins.getBytes()).hex(), "text": str(ins)})
    return {"items": out}


def write_tx(p, what, fn):
    with wlock:
        tx = p.program.startTransaction(what)
        ok = False
        try:
            r = fn()
            ok = True
            return r
        finally:
            p.program.endTransaction(tx, ok)


def ep_rename_function(p, q):
    f = p.fm.getFunctionAt(addr(p, q["address"]))
    if f is None:
        raise ValueError("no function starts at " + q["address"])
    old = str(f.getName())
    for o in sharing(p, q["address"]):
        g = o.fm.getFunctionAt(addr(o, q["address"]))
        if g is not None:
            write_tx(o, "rename %s" % q["address"], lambda: g.setName(q["new_name"], SourceType.USER_DEFINED))
    return {"address": astr(f.getEntryPoint()), "old_name": old, "new_name": q["new_name"]}


def ep_set_comment(p, q):
    t = getattr(CommentType, q.get("type", "PRE"))
    for o in sharing(p, q["address"]):
        write_tx(o, "comment %s" % q["address"],
                 lambda: o.listing.setComment(addr(o, q["address"]), t, q.get("text") or None))
    return {"address": q["address"], "type": q.get("type", "PRE")}


BASE_TYPES = {"u8": ByteDataType(), "u16": UnsignedShortDataType(),
              "u32": UnsignedIntegerDataType(), "ptr": PointerDataType()}


def parse_type(t):
    """Same grammar as ghidra_scripts/SetupGlobals.java parseType."""
    if t in ("", "-"):
        return None
    n = 0
    if "[" in t:
        n = int(t[t.index("[") + 1:t.index("]")])
        t = t[:t.index("[")]
    if t not in BASE_TYPES:
        raise ValueError("type %r (u8 u16 u32 ptr, T[N], -)" % t)
    base = BASE_TYPES[t]
    return ArrayDataType(base, n, base.getLength()) if n > 0 else base


def set_global(p, a, name, t):
    """Caller holds a transaction. Make `name` the only label at a; apply type."""
    st = p.program.getSymbolTable()
    dt = parse_type(t)
    keep = None
    for s in list(st.getSymbols(a)):
        if str(s.getName()) == name:
            keep = s
    if keep is None:
        keep = st.createLabel(a, name, SourceType.USER_DEFINED)
    keep.setPrimary()
    removed = []
    for s in list(st.getSymbols(a)):
        if s != keep and s.getSymbolType() == SymbolType.LABEL:
            removed.append(str(s.getName()))
            s.delete()
    if dt is not None:
        p.listing.clearCodeUnits(a, a.add(dt.getLength() - 1), False)
        p.listing.createData(a, dt)
    return removed


def ep_set_global(p, q):
    removed = []
    for o in sharing(p, q["address"]):
        a = addr(o, q["address"])
        r = write_tx(o, "set_global %s" % a, lambda: set_global(o, a, q["name"], q.get("type", "-")))
        removed += r if o is p else []
    return {"address": q["address"], "name": q["name"], "type": q.get("type", "-"), "removed": removed}


def ep_apply_globals(p, q):
    path = Path(q.get("path") or ROOT / "annotations/globals.txt")
    lines = []
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        if line:
            f = line.split()
            lines.append((addr(p, f[0]), f[1], f[2] if len(f) > 2 else "-"))

    def run():
        removed = []
        for a, n, t in lines:
            removed += ["%s:%s" % (a, x) for x in set_global(p, a, n, t)]
        return removed
    removed = write_tx(p, "apply_globals", run)
    return {"applied": len(lines), "removed": removed}


GET = {"/program_info": ep_program_info, "/functions": ep_functions, "/function": ep_function,
       "/function_bodies": ep_function_bodies,
       "/xrefs_to": ep_xrefs_to, "/xrefs_from": ep_xrefs_from, "/decompile": ep_decompile,
       "/disassemble": ep_disassemble}
POST = {"/rename_function": ep_rename_function, "/set_global": ep_set_global,
        "/apply_globals": ep_apply_globals, "/set_comment": ep_set_comment}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _run(self, table, q):
        u = urllib.parse.urlparse(self.path)
        try:
            fn = table.get(u.path)
            if fn is None:
                raise KeyError("unknown endpoint %s" % u.path)
            p = progs.get(q.get("program")) if q.get("program") else first
            if p is None:
                raise KeyError("no program %r (serving %s)" % (q["program"], " ".join(progs)))
            body, code = {"success": True, "data": fn(p, q)}, 200
        except KeyError as e:
            body, code = {"success": False, "error": str(e)}, 404
        except Exception as e:
            body, code = {"success": False, "error": "%s: %s" % (type(e).__name__, e)}, 400
        b = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        self._run(GET, q)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode()).items()}
        self._run(POST, q)


srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
log.info("serving %s: harness API on http://127.0.0.1:%d/", " ".join(progs), args.port)


def save(why):
    with wlock:
        for p in progs.values():
            if p.program.isChanged():
                p.program.save("ghidra_serve: %s" % why, TaskMonitor.DUMMY)
                log.info("saved %s (%s)", p.name, why)


last = time.monotonic()
try:
    while not stop:
        time.sleep(0.5)
        if time.monotonic() - last >= SAVE_EVERY:
            last = time.monotonic()
            try:
                save("periodic")
            except Exception:
                log.exception("periodic save failed")
finally:
    srv.shutdown()
    if mcp is not None:
        mcp.stop()
    for p in progs.values():
        while not p.decomp_pool.empty():
            p.decomp_pool.get().dispose()
    try:
        save("shutdown")
    finally:
        for p in progs.values():
            p.program.release(p.consumer)
        project.close()
        log.info("closed")
