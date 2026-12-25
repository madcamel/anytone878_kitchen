#!/usr/bin/env python3
"""note.py ADDR [TYPE] text... : set a comment live and record it in annotations comments.txt.

TYPE: PRE (default, shows above the line in the decompiler) EOL POST PLATE REPEATABLE; a literal
\\n is a newline; empty text ('') removes the comment. Works on the MCU program and, through
scripts/sct PROG note, on a baseband program (data addresses as data:1234)."""
import sys

import gh
import hcfg

if len(sys.argv) < 3:
    sys.exit(__doc__)
a, rest = sys.argv[1].lower().replace("0x", ""), sys.argv[2:]
typ = rest.pop(0) if rest[0] in ("EOL", "PRE", "POST", "PLATE", "REPEATABLE") else "PRE"
text = " ".join(rest)
data = a.startswith("data:")
n = int(a.split(":")[-1], 16)
key = ("data:%04x" if data else "%04x") % n if hcfg.SCT else "%08x" % n
gh.post("set_comment", address=key, type=typ, text=text.replace("\\n", "\n"))
p = hcfg.annot_path("comments", "data" if data else "code", n)
lock = hcfg.annot_lock()                # held until exit
lines = p.read_text().splitlines() if p.exists() else []
lines = [l for l in lines if l.split(" ")[:2] != [key, typ]]
if text:
    lines.append("%s %s %s" % (key, typ, text))
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text("\n".join(lines) + "\n")
print("%s %s -> %s" % (key, "set" if text else "removed", p))
