#!/usr/bin/env python3
"""check_names.py : enforce "name as you go" (OVERVIEW.md). Run by scripts/selftest.sh.

Fails on, in every text file of the repo (tracked or new):
  - Ghidra placeholders (function / data / literal-pool / label names ending in an 8-digit address, and
    the old g_ + address form): name the thing with ren.py / globs.py, or use the name it already has
and, in *.md and the comments in annotations/ (MCU addresses only, not the SCT3258 docs):
  - RAM addresses that no entry of globals.txt covers.
Not sure what it is? Don't name it: `note.py ADDR "UNSURE: what is known, what isn't"` makes the address pass.
Never invent a name to get past this check. Memory-map boundaries and scratch areas are not variables: they are listed in BOUNDS."""
import re
import subprocess
import sys

import hcfg

SKIP = re.compile(r"(vendor|firmware|out|work|docs/ref)/|annotations/functions\.txt$")
PLACEHOLDER = re.compile(r"\b_?(?:FUN|DAT|PTR|LAB|SUB|UNK|g)_[0-9a-fA-F]{8}\b")
RAM = re.compile(r"(?<![0-9A-Za-z])(?:0x)?(200[01][0-9A-Fa-f]{4})(?![0-9A-Za-z])")
SIZE = {"u8": 1, "u16": 2, "u32": 4, "ptr": 4, "-": 1}
BOUNDS = {int(a, 16) for a in """
20000000 2000189C 200018A0 20001EFF 2000209C 20003000 20003B34 20007634 20007C00 20009F10 20014F20
20015720 20015858 20016000 20017F00 20017FFF 20018000""".split()}


def covered():
    """Addresses of every named global, whole arrays included."""
    out = set()
    for line in (hcfg.ANNOT / "globals.txt").read_text().splitlines():
        f = line.partition("#")[0].split()
        if len(f) < 2:
            continue
        m = re.fullmatch(r"(\w+)\[(\d+)\]", f[2]) if len(f) > 2 else None
        n = SIZE[m[1]] * int(m[2]) if m else SIZE[f[2] if len(f) > 2 else "-"]
        out.update(range(int(f[0], 16), int(f[0], 16) + n))
    return out


def unsure():
    """Addresses with an UNSURE note in comments.txt."""
    rows = (line.split(" ", 2) for line in (hcfg.ANNOT / "comments.txt").read_text().splitlines())
    return {int(r[0], 16) for r in rows if len(r) == 3 and r[2].startswith("UNSURE:")}


def main():
    noted, bad = unsure(), 0
    named = covered() | BOUNDS | noted
    files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=hcfg.ROOT, check=True,
                           capture_output=True, text=True).stdout.splitlines()
    for f in files:
        p = hcfg.ROOT / f
        if SKIP.match(f) or not p.is_file():
            continue
        try:
            text = p.read_text()
        except UnicodeDecodeError:
            continue
        ram = "sct3258" not in f and (f.endswith(".md") or f.startswith("annotations/"))
        for i, line in enumerate(text.splitlines(), 1):
            hits = [h for h in PLACEHOLDER.findall(line) if int(h[-8:], 16) not in noted]
            if ram:
                body = line.partition("#")[2] if f.endswith("globals.txt") else line
                hits += [a for a in RAM.findall(body) if int(a, 16) not in named]
            for h in hits:
                print("%s:%d: %s: use its name, or name it if sure, or add an UNSURE note" % (f, i, h))
                bad += 1
    print("%d unnamed references" % bad)
    return bad > 0


if __name__ == "__main__":
    sys.exit(main())
