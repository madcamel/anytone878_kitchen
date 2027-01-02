#!/usr/bin/env python3
"""selftest_key.py [--files] COMMAND.. : hash of everything a self-test command depends on, so scripts/selftest.sh can skip
it when nothing changed (--files: list the files instead).

Counted in: the command line, D878_* variables, the Python and clang versions, installed packages, firmware/, annotations/
(not comments), the baseline images, every repo module the command's scripts import (also inside functions), data files in tools/ and patches/,
and the sources of the mods named on the command line plus any mod those refer to. Not counted: other mods, docs, the mods'
bench scripts. Reading a new kind of file from a build or a mod test? Check it shows up in --files."""
import ast
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import hcfg  # noqa: E402

MODS = ROOT / "patches/mods"


def data(d):
    return {p for p in d.iterdir() if p.is_file() and p.suffix not in (".py", ".md", ".pyc")}


def imports(p):
    for n in ast.walk(ast.parse(p.read_text())):
        names = [a.name for a in n.names] if isinstance(n, ast.Import) else \
            [n.module or ""] + ["%s.%s" % (n.module, a.name) for a in n.names] if isinstance(n, ast.ImportFrom) else []
        for name in names:
            for d in (p.parent, ROOT / "tools", ROOT / "patches"):
                at = d.joinpath(*name.split("."))
                hit = [q for q in (at.with_suffix(".py"), at / "__init__.py", at.parent / "__init__.py") if name and q.exists()]
                if hit: yield from hit; break


def files(cmd):
    args = [Path(a).resolve() for a in cmd[1:] if Path(a).is_file()]
    build = any(p.name == "modbuild.py" for p in args)
    out = {p for p in (ROOT / "annotations").rglob("*.txt") if p.name != "comments.txt"} | set(args)
    for d in ("firmware", "tools", "tools/sct_asm", "patches", "patches/selfflash", "patches/mods"): out |= data(ROOT / d)
    if build: out |= set((ROOT / "out").glob("*_bandunlock_r1_dbg2/*.bin"))      # the baseline mods are built on
    names = {p.parent.name for p in MODS.glob("*/mod.py")}
    mods = ({a for a in cmd if a in names} | ({"snake"} - ({"snake"} if "--no-snake" in cmd else set()))) if build else set()
    todo, done = [Path(__file__).resolve()] + [p for p in args if p.suffix == ".py"], set()
    while todo:
        p = todo.pop()
        if p in done: continue
        done.add(p); todo += imports(p)
    while mods:
        m = mods.pop(); main = MODS / m / "mod.py"
        if main in done: continue
        src = data(MODS / m); out |= src; todo = [main]
        while todo:
            p = todo.pop()
            if p in done: continue
            done.add(p); todo += imports(p)
        text = "".join(p.read_text(errors="replace") for p in src | {main})
        mods |= {n for n in names if re.search(r"[\"'/]%s[\"'/.]" % n, text)}
    return sorted(out | done)


def main():
    cmd = sys.argv[1:]
    if cmd[:1] == ["--files"]:
        print("\n".join(str(p.relative_to(ROOT)) for p in files(cmd[1:]))); return
    h = hashlib.sha256()
    add = lambda s: h.update(str(s).encode() + b"\0")
    for a in cmd: add(a)
    for k in sorted(os.environ):
        if k.startswith("D878_"): add(k + "=" + os.environ[k])
    add(sys.version); add(subprocess.run([hcfg.clang(), "--version"], capture_output=True, text=True).stdout)
    for p in sorted(Path(sys.prefix).glob("lib/python*/site-packages/*.dist-info")): add(p.name)
    for p in files(cmd):
        add(p.relative_to(ROOT) if p.is_relative_to(ROOT) else p); h.update(hashlib.sha256(p.read_bytes()).digest())
    print(h.hexdigest())


if __name__ == "__main__":
    main()
