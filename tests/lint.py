#!/usr/bin/env python3
"""lint.py : every Python file compiles, every module it imports exists in the repo or the .venv (also inside functions), and
no global name is used that the file never defines. Catches scripts broken by a move or rename without needing the radio."""
import ast
import builtins
import importlib.util
import subprocess
import symtable
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
bad = []


def undefined(text, f):
    """Names read as globals but never bound. Files with `import *` or exec can't be judged."""
    if "import *" in text or "exec(open" in text: return []
    bound, used = set(dir(builtins)) | {"__file__"}, set()

    def walk(t):
        for x in t.get_symbols():
            top = t.get_type() == "module"
            if (top or x.is_declared_global()) and (x.is_assigned() or x.is_imported() or x.is_namespace()): bound.add(x.get_name())
            if x.is_referenced() and (top or x.is_global()): used.add(x.get_name())
        for c in t.get_children(): walk(c)
    walk(symtable.symtable(text, f, "exec"))
    return sorted(used - bound)


for f in subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "--", "tools", "tests", "scripts", "patches"], cwd=ROOT,
                        check=True, capture_output=True, text=True).stdout.splitlines():
    p = ROOT / f
    if p.suffix != ".py" or not p.is_file() or p.is_symlink(): continue
    try:
        tree = ast.parse(p.read_text(), f)
        compile(tree, f, "exec")
    except SyntaxError as e:
        bad.append("%s:%s: %s" % (f, e.lineno, e.msg)); continue
    bad += ["%s: %s is never defined" % (f, n) for n in undefined(p.read_text(), f)]
    mod = next((d for d in p.parents if d.parent == ROOT / "patches/mods"), p.parent)
    dirs = [p.parent, p.parent.parent, mod, ROOT / "tools", ROOT / "patches"]
    for n in ast.walk(tree):
        if isinstance(n, ast.Import): names = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.level == 0:
            names = ["%s.%s" % (n.module, a.name) for a in n.names] if n.module == "kit" else [n.module]
        else: continue
        for name in names:
            at = [d.joinpath(*name.split(".")) for d in dirs]
            if any(a.with_suffix(".py").exists() or (a / "__init__.py").exists() for a in at): continue
            try: found = importlib.util.find_spec(name.split(".")[0])
            except (ImportError, ValueError): found = None
            if not found and name.split(".")[0] not in ("pyghidra", "jpype", "ghidra", "java"): bad.append("%s:%d: no module %s" % (f, n.lineno, name))
print("\n".join(bad) or "ok")
sys.exit(1 if bad else 0)
