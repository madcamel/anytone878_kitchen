"""Tiny client for the harness API served by scripts/ghidra_serve.py (see its docstring)."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

import hcfg


class ApiError(Exception):
    pass


def _call(req):
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        d = json.load(e)
    except urllib.error.URLError as e:
        raise ApiError("harness API not reachable at %s (scripts/ghidractl start): %s" % (hcfg.API, e.reason))
    if not d.get("success"):
        raise ApiError(d.get("error", "error"))
    return d["data"]


def get(ep, **params):
    if hcfg.SCT:
        params["program"] = hcfg.SCT
    return _call(hcfg.API + ep + "?" + urllib.parse.urlencode(params))


def post(ep, **params):
    if hcfg.SCT:
        params["program"] = hcfg.SCT
    return _call(urllib.request.Request(hcfg.API + ep, data=urllib.parse.urlencode(params).encode()))


def ahex(a):
    if isinstance(a, str) and a.startswith("data:"):
        return a
    return "0x%x" % a if isinstance(a, int) else (a if a.lower().startswith("0x") else "0x" + a)


def functions():
    out, off = [], 0
    while True:
        d = get("functions", offset=off, limit=2000)
        out += d["items"]
        if not d["has_more"]:
            return out
        off += 2000


def decompile(a):
    return get("decompile", address=ahex(a))["code"]


def function(a):
    return get("function", address=ahex(a))


def xrefs_to(a, limit=500):
    return get("xrefs_to", address=ahex(a), limit=limit)["items"]


def disassemble(a):
    return get("disassemble", address=ahex(a))["items"]


def rename(a, name):
    return post("rename_function", address=ahex(a), new_name=name)


def data(a):
    """A RAM address for the API: the baseband's data memory is a separate space."""
    return "data:%04x" % a if hcfg.SCT else a


def set_global(a, name, typ="-"):
    a = data(a)
    return post("set_global", address=ahex(a), name=name, type=typ)


def apply_globals(path=""):
    return post("apply_globals", path=path)


def xrefs_from(a, limit=2000):
    return get("xrefs_from", address=ahex(a), limit=limit)["items"]


_names = None


def resolve(s):
    """Address from hex ('0x0807..', '0807..') or a function / globals.txt name. Baseband (hcfg.SCT):
    'data:2192', 'd2192' or a global's name gives a "data:" string, bare hex is a code address."""
    global _names
    if hcfg.SCT and re.fullmatch(r"(data:|d)[0-9a-fA-F]{4}", s):
        return "data:" + s[-4:].lower()
    try:
        return int(s, 16)
    except ValueError:
        pass
    if _names is None:
        _names = {}
        files = {hcfg.annot_path("globals")} | {hcfg.annot_path("globals", "data", a) for a in range(0, 65536, 8)}
        for g in files:
            for line in g.read_text().splitlines() if g.exists() else ():
                f = line.split("#")[0].split()
                if len(f) >= 2:
                    _names[f[1]] = data(int(f[0], 16))
        for f in functions():
            _names.setdefault(f["name"], int(f["address"], 16))
    if s not in _names:
        raise ApiError("unknown name %r" % s)
    return _names[s]
