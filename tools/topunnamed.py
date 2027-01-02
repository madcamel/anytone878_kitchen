#!/usr/bin/env python3
"""topunnamed.py [-n N] : unnamed functions ranked by incoming call sites.

Ranks FUN_/DAT_ symbols by distinct caller functions and total call sites, against the running
harness API. Work top-down with the mapping loop (trace.py -> ren.py -> names_snapshot.py)."""
import concurrent.futures
import re
import sys

import gh


def main():
    n = 40
    args = sys.argv[1:]
    while args and args[0].startswith("-"):
        if args[0] == "-n":
            n = int(args[1])
            args = args[2:]
        else:
            sys.exit(__doc__)
    funcs = gh.functions()
    unt = [f for f in funcs if re.fullmatch(r"(FUN|DAT)_[0-9a-f]+", f["name"])]

    def count(f):
        sites, callers = 0, set()
        for x in gh.xrefs_to(int(f["address"], 16), limit=5000):
            if "CALL" in x["type"]:
                sites += 1
                ff = x.get("from_function")
                if ff:
                    callers.add(ff["address"])
        return (len(callers), sites, f["name"], f["address"])

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        res = list(ex.map(count, unt))
    res.sort(reverse=True)
    print("%d functions, %d unnamed" % (len(funcs), len(unt)))
    for callers, sites, name, addr in res[:n]:
        print("%5d callers %5d sites  %s %s" % (callers, sites, addr, name))


if __name__ == "__main__":
    main()
