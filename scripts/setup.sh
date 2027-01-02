#!/bin/bash
# Fresh checkout -> working environment. Safe to re-run: does only what's missing.
#   scripts/setup.sh [FIRMWARE.zip|FOLDER ...]        build, flash and debug
#   scripts/setup.sh --re [FIRMWARE.zip|FOLDER ...]   also reverse engineering: Ghidra, the analyzed
#                                                     project and its service (~570 MB, ~5 min)
# Firmware: files given here or dropped in the repo root (D878*), else downloaded from the distributor.
# Never uses sudo; it stops and says what to install.
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd); cd "$ROOT"
PY=$ROOT/.venv/bin/python
RE=; [ "$1" = --re ] && { RE=1; shift; }
case "$1" in -*) sed -n '2,8p' "$0"; exit 2 ;; esac
step() { echo; echo "== $1"; }

step "system packages"
miss=()
for c in python3 curl; do command -v $c >/dev/null || miss+=($c); done
CC=${D878_CLANG:-$(command -v clang-14 || command -v clang)}
[ -n "$CC" ] || miss+=(clang-14)
[ -n "$RE" ] && for c in java unzip; do command -v $c >/dev/null || miss+=($c); done
[ ${#miss[@]} = 0 ] || { echo "please install: ${miss[*]}  (java = a JDK, 21 or later)"; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "python3 is older than 3.10"; exit 1; }
"$CC" --version | grep -q 'version 14\.' ||
	echo "warning: $CC isn't clang 14, so the builds won't match the pinned hashes: install clang-14 (or set D878_CLANG)"
echo ok

step "Python environment (.venv)"
[ -n "$RE" ] && scripts/get_ghidra.sh
if ! "$PY" -c 'import capstone, keystone, unicorn, serial, numpy, xlrd, cryptography' 2>/dev/null ||
	{ [ -n "$RE" ] && ! "$PY" -c 'import pyghidra' 2>/dev/null; }; then scripts/setup_venv.sh; else echo ok; fi

step "stock firmware"
if ! "$PY" scripts/get_firmware.py --check; then
	shopt -s nullglob
	src=("$@"); [ ${#src[@]} = 0 ] && src=("$ROOT"/D878*)
	if [ ${#src[@]} = 0 ]; then "$PY" scripts/get_firmware.py --download || true
	else "$PY" scripts/get_firmware.py "${src[@]}"; fi
	"$PY" scripts/get_firmware.py --check uv >/dev/null || { echo "The D878UV firmware is needed for every model."; exit 1; }
fi

if [ -n "$RE" ]; then
	step "Ghidra project"
	if [ -f work/ghidra/d878.gpr ]; then echo ok; else scripts/bootstrap.sh; fi
	scripts/ghidractl start
fi

step "baseline builds and self-test"
scripts/selftest.sh
echo
echo "Ready. Next: back up the radio (tools/radio.py dump), build mods (patches/modbuild.py --list), flash (tools/flash.py)."
