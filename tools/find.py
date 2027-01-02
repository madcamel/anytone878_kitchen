#!/usr/bin/env python3
"""find.py : is there already a script or a function for this? Run it before writing a new one.

  find.py WORD..               best matches first: scripts in tools/, scripts/, patches/ and the mods' own test scripts,
                               with the functions that match (import those rather than copying them)
  find.py --branches WORD..    the same with full entries for files that exist only on other local branches, which are
                               otherwise just named at the end (read one: git show BRANCH:PATH)
  find.py --list               every script with its summary
  find.py --check              for scripts/selftest.sh: every script has a summary, tools/README.md lists every tool,
                               the files named in CLAUDE.md, OVERVIEW.md and tools/README.md exist

Matches parts of words ("demod" finds "demodulator") in file names, summaries, help texts and function names."""
import argparse
import ast
import re
import subprocess
import sys

import hcfg

DIRS = ("tools", "scripts", "patches")
SKIP = re.compile(r"(^|/)(\.venv|site-packages|ref)/|/mod\.py$")      # mod.py = the mods themselves: docs/mods.md
README = "tools/README.md"
SAME = {"transmit": ["hackrf_transfer", "tx"], "receive": ["rx"], "register": ["reg"], "registers": ["reg"],
        "codeplug": ["nand"], "disassemble": ["disas"], "decompile": ["decr"], "rename": ["ren.py"], "screenshot": ["screen", "picture"]}


def git(*args):
    return subprocess.run(["git", *args], cwd=hcfg.ROOT, check=True, capture_output=True).stdout.decode(errors="replace")


def is_script(path, head):
    return not SKIP.search(path) and (path.endswith((".py", ".sh")) or head.startswith("#!"))


def describe(path, text):
    """(summary, help text, [(line, function, its docstring)])"""
    if not path.endswith(".py"):
        doc = []
        for line in text.splitlines()[1:]:
            if not line.startswith("#"): break
            doc.append(line.lstrip("# "))
        return (doc or [""])[0], "\n".join(doc), []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return "", "", []
    doc, funcs = ast.get_docstring(tree) or "", []
    for n in tree.body:
        for f in [n] + (n.body if isinstance(n, ast.ClassDef) else []):
            if isinstance(f, (ast.FunctionDef, ast.ClassDef)) and f.name[:1] != "_" and f.name not in ("main", "on_term"):
                name = f.name if f is n else n.name + "." + f.name
                funcs.append((f.lineno, name, ast.get_docstring(f) or ""))
    return " ".join(doc.split("\n\n")[0].split()), doc, funcs


def rows():
    """{tool file name: its row in tools/README.md}"""
    out = {}
    for line in (hcfg.ROOT / README).read_text().splitlines():
        if line.startswith("|"):
            for name in re.findall(r"`([\w.]+\.\w+)`", line.split("|")[1]):
                out[name] = line.split("|")[2].strip()
    return out


def here():
    for path in git("ls-files", "-co", "--exclude-standard", "--", *DIRS).splitlines():
        p = hcfg.ROOT / path
        if p.is_file() and not p.is_symlink() and not SKIP.search(path):
            text = p.read_text(errors="replace")
            if is_script(path, text[:2]):
                yield "", path, text


def elsewhere():
    """Scripts at paths this checkout doesn't have, once each (many branches share them)."""
    have, seen = set(git("ls-files", "-co", "--exclude-standard").splitlines()), set()
    for branch in git("for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", "refs/heads").splitlines():
        for line in git("ls-tree", "-r", branch).splitlines():
            meta, path = line.split("\t", 1)
            blob = meta.split()[2]
            if path in have or blob in seen or SKIP.search(path) or not path.endswith((".py", ".sh")): continue
            seen.add(blob)
            yield branch, path, git("cat-file", "blob", blob)


def search(words, items):
    """[(score, branch, path, summary, matching functions)]; a file must match every word, or most of several"""
    curated, out = rows(), []
    for branch, path, text in items:
        summary, doc, funcs = describe(path, text)
        row = curated.get(path.split("/")[-1], "") if path.startswith("tools/") else ""
        score, found, hits = 0, 0, {}
        for w in words:
            alts = [w] + SAME.get(w, [])
            has = lambda s: any(re.search(r"(?<![a-z0-9])" + re.escape(a) if len(a) < 4 else re.escape(a), s.lower()) for a in alts)
            s = 6 * has(path.split("/")[-1]) + 4 * has(summary + " " + row) + 2 * has(path) + 2 * has(doc)
            for f in funcs:
                if has(f[1].replace("_", " ") + " " + f[1]) or has(f[2]):
                    hits[f[0]] = f; s += 3 if not s else 1
            score += s; found += bool(s)
        if found >= max(1, len(words) - (len(words) > 2)):
            out.append((score + 20 * found, branch, path, row or summary, list(hits.values())))
    return sorted(out, key=lambda x: (-x[0], x[2]))


def short(s, n=150):
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " ..."


def check():
    bad, curated = [], rows()
    for _, path, text in here():
        if not describe(path, text)[0]:
            bad.append("%s: no summary (docstring, or a comment on line 2)" % path)
    for path in git("ls-files", "-co", "--exclude-standard", "--", "tools").splitlines():
        name = path.split("/")[-1]
        if (hcfg.ROOT / path).is_file() and name != "README.md" and name not in curated:
            bad.append("%s: not listed in %s" % (path, README))
    bad += ["%s lists %s, which doesn't exist" % (README, n) for n in curated if not (hcfg.ROOT / "tools" / n).exists()]
    for doc in ("CLAUDE.md", "OVERVIEW.md", README):
        for p in sorted(set(re.findall(r"(?<![\w/.-])(?:tools|scripts|patches|docs)/[\w./+-]*[\w/](?![\w*<{])", (hcfg.ROOT / doc).read_text()))):
            if not p.startswith("docs/ref/") and not (hcfg.ROOT / p).exists():
                bad.append("%s names %s, which doesn't exist" % (doc, p))
    print("\n".join(bad) or "ok")
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("words", nargs="*", metavar="WORD")
    ap.add_argument("--branches", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("-n", type=int, default=10, help="results to show (default 10)")
    a = ap.parse_args()
    if a.check: return check()
    if a.list:
        for _, path, text in here(): print("%-44s %s" % (path, short(describe(path, text)[0], 120)))
        return 0
    words = [w.lower() for arg in a.words for w in arg.split()]
    if not words: ap.error("what are you looking for?")
    res = search(words, here()); more = search(words, elsewhere())
    for part, n in ((res, a.n), (more if a.branches else [], a.n)):
        for _, branch, path, summary, funcs in part[:n]:
            print("%s%s\n    %s" % (branch + ":" if branch else "", path, short(summary)))
            for line, name, doc in funcs[:4]:
                print("    line %-4d %s%s" % (line, name, "  - " + short(" ".join(doc.split()), 90) if doc else ""))
        if len(part) > n: print("(%d more: -n %d)" % (len(part) - n, len(part)))
    if more and not a.branches:
        print("only on other branches (--branches for details): " + ", ".join(b + ":" + p for _, b, p, _, _ in more[:3]))
    if not res and not more:
        print("nothing found; try fewer or other words")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
