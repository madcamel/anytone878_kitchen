#!/bin/bash
# Harness self-test. Offline checks always run; API checks run if scripts/ghidractl is up.
# Exit status 0 = all passed. Checks run in parallel (JOBS=n, default: all cores; JOBS=1 = one by one)
# and print in order. A check that needs another one's output goes after a `flush`.
#   selftest.sh            everything; builds and emulations whose inputs haven't changed since they last passed are
#                          skipped and shown as "unchanged" (scripts/selftest_key.py says what counts as an input)
#   selftest.sh --quick    only what builds no firmware (seconds): for changes to docs, names and host tools
#   selftest.sh --fresh    everything, nothing skipped
QUICK=; FRESH=
for a in "$@"; do case $a in --quick) QUICK=1;; --fresh) FRESH=1;; *) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 2;; esac; done
ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY=$ROOT/.venv/bin/python
JOBS=${JOBS:-$(nproc)}
mkdir -p "$ROOT/out"
T=$(mktemp -d "$ROOT/out/selftest.XXXXXX") || exit 1
trap 'rm -rf "$T"' EXIT
trap 'for p in $(jobs -p); do pkill -P "$p"; kill "$p"; done 2>/dev/null; wait; exit 130' INT TERM
fail=0; pids=()
ok()  { echo "  ok    $1"; }
bad() { echo "  FAIL  $1"; return 1; }
# job CMD...: run in the background (at most JOBS at once), output kept for flush
job() {
	while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do wait -n; done
	"$@" <&0 >"$T/${#pids[@]}" 2>&1 &
	pids+=($!)
}
# flush: wait for every job so far and print the results in order
flush() {
	local i
	for i in "${!pids[@]}"; do wait "${pids[$i]}" || fail=1; cat "$T/$i"; done
	pids=()
}
check() { job run_check "$@"; }
run_check() { local desc=$1; shift; if "$@" >/dev/null 2>&1; then ok "$desc"; else bad "$desc"; fi; }
# cached DESC CMD...: like check, but skipped if it passed before with the same inputs and the images it wrote are intact
CACHE=$ROOT/out/.selftest
cached() { job run_cached "$@"; }
key() { "$PY" "$ROOT/scripts/selftest_key.py" "$@"; }
hit() { [ -z "$FRESH" ] && [ -n "$1" ] && [ -f "$CACHE/$1" ] && { [ ! -s "$CACHE/$1" ] || sha256sum --status -c "$CACHE/$1"; } 2>/dev/null; }
# remember KEY LOG CMD...: record a pass with the images named in its log, unless an input changed while it ran
remember() {
	local k=$1 log=$2 t; shift 2
	[ -n "$k" ] && [ "$(key "$@")" = "$k" ] || return 0
	mkdir -p "$CACHE"; t=$(mktemp "$CACHE/tmp.XXXXXX") && sed -nE 's/^wrote (.*)  sha256 ([0-9a-f]{64}).*/\2  \1/p' "$log" >"$t" && mv "$t" "$CACHE/$k"
}
run_cached() {
	local desc=$1 k log; shift; k=$(key "$@")
	hit "$k" && { ok "$desc (unchanged)"; return; }
	log=$(mktemp "$T/log.XXXXXX")
	if "$@" >"$log" 2>&1; then ok "$desc"; remember "$k" "$log" "$@"; else bad "$desc"; fi
}
sha() { sha256sum "$1" 2>/dev/null | cut -c1-64; }

[ -x "$PY" ] || { echo "no .venv: run scripts/setup.sh"; exit 1; }
"$PY" "$ROOT/scripts/get_firmware.py" --check uv >/dev/null || { echo "no D878UV firmware: run scripts/setup.sh"; exit 1; }
# The UVII firmware is optional: without it the UVII checks are skipped.
MODELS=uv; "$PY" "$ROOT/scripts/get_firmware.py" --check uvii >/dev/null && MODELS="uv uvii"
uvii() { [ "$MODELS" != uv ]; }

echo "environment"
check ".venv present" test -x "$PY"
check "python deps import" "$PY" -c "import capstone, keystone, unicorn, serial"
check "firmware/ D878UV stock image" "$PY" -c "import sys; sys.path.insert(0,'$ROOT/tools'); import hcfg; hcfg.load_fw('uv')"
uvii && check "firmware/ D878UVII stock image" "$PY" -c "import sys; sys.path.insert(0,'$ROOT/tools'); import hcfg; hcfg.load_fw('uvii')"
check "all python compiles" "$PY" -m py_compile "$ROOT"/tools/*.py "$ROOT"/patches/*.py "$ROOT"/scripts/*.py
flush

if [ -z "$QUICK" ]; then
echo "patch builds (each builder emulates its stubs before writing)"
build() { job run_build "$@"; }
run_build() {  # name, expected sha256, output, command...
	local n=$1 want=$2 f=$3 k; shift 3; k=$(key "$@")
	hit "$k" && [ "$(sha "$f")" = "$want" ] && { ok "$n (unchanged)"; return; }
	if "$@" >/dev/null 2>&1 && [ "$(sha "$f")" = "$want" ]; then ok "$n"; remember "$k" /dev/null "$@"; else bad "$n (got $(sha "$f" | cut -c1-12))"; fi
}
build "band-unlock r1 D878UV" 88bd6a332dfb14ecebc1d480ede44a91a4270a81cbd51121165ecfedfaa3a4d9 \
	"$ROOT/out/D878UV_V4.00_bandunlock_r1/D878UV_V4.00_bandunlock_r1.bin" "$PY" "$ROOT/patches/mkpatch_bandunlock.py" uv
uvii && build "band-unlock r1 D878UVII" 5ef9415eb00660fd236e8da3bf3bd01b5719f43b33b8503a1a25ddd8e4cbb301 \
	"$ROOT/out/D878UVII_V4.00_bandunlock_r1/D878UVII_V4.00_bandunlock_r1.bin" "$PY" "$ROOT/patches/mkpatch_bandunlock.py" uvii
flush   # the debug channel goes on top of band-unlock
build "debug channel v2 (on r1) D878UV" 52ad22053fbfa64615bada2bbf5242b5e9630430049aab1244cb2538e2a033c8 \
	"$ROOT/out/D878UV_V4.00_bandunlock_r1_dbg2/D878UV_V4.00_bandunlock_r1_dbg2.bin" "$PY" "$ROOT/patches/mkpatch_debug.py"
uvii && build "debug channel v2 (on r1) D878UVII" 86b9c9bcefbb89b3040be348ebcf0b9cb0c5bffd45940f6c8f073f9889aa0749 \
	"$ROOT/out/D878UVII_V4.00_bandunlock_r1_dbg2/D878UVII_V4.00_bandunlock_r1_dbg2.bin" "$PY" "$ROOT/patches/mkpatch_debug.py" uvii
flush   # mods go on top of both; the UVII build above also refreshes the address map in work/model
build "mods: baseline + capture" 84edf634835ba1380fcc2cc874fd10153c130768615358e304dfb59b0ab9a58c \
	"$ROOT/out/D878UV_V4.00_nosnake_base+capture/D878UV_V4.00_nosnake_base+capture.bin" "$PY" "$ROOT/patches/modbuild.py" --no-snake capture
build "mods: baseline + aprs_rx" 1685f066c751b5d8bf9ee0e9c59a85890726560cb10944901d2b9d9f43a70aa6 \
	"$ROOT/out/D878UV_V4.00_nosnake_base+aprs_rx/D878UV_V4.00_nosnake_base+aprs_rx.bin" "$PY" "$ROOT/patches/modbuild.py" --no-snake aprs_rx
build "mods: baseline + aprs_rx + scope" c95e88bcd6e533ed1f4cdcf3fdf8ec938e6034cf315e8244f48c454b58cc03f3 \
	"$ROOT/out/D878UV_V4.00_nosnake_base+aprs_rx+scope/D878UV_V4.00_nosnake_base+aprs_rx+scope.bin" "$PY" "$ROOT/patches/modbuild.py" --no-snake aprs_rx scope
build "mods: baseline + ais" 14a03c718c26cdd924858b4acd3939d7eaa7c7797b98947af04511664d508dfa \
	"$ROOT/out/D878UV_V4.00_nosnake_base+ais/D878UV_V4.00_nosnake_base+ais.bin" "$PY" "$ROOT/patches/modbuild.py" --no-snake ais
build "mods: baseline + tnc + ais + scope (chained hooks)" 14f8535798d108f45d273e25fa14fe49890c959f8e5d9bb36bf9516d8dabac5d \
	"$ROOT/out/D878UV_V4.00_nosnake_base+tnc+ais+scope/D878UV_V4.00_nosnake_base+tnc+ais+scope.bin" "$PY" "$ROOT/patches/modbuild.py" --no-snake tnc ais scope
for model in $MODELS; do
	cached "mods $model: tnc ais scope knobmenu fastscan scanstay selfflash (each test emulated on the $model image)" \
		"$PY" -I "$ROOT/patches/modbuild.py" --model $model tnc ais scope knobmenu fastscan scanstay selfflash
done
for model in $MODELS; do
	cached "mods $model: the same with dmrmodem, finevol, volts, novoiceid and band220" \
		"$PY" -I "$ROOT/patches/modbuild.py" --model $model tnc ais scope knobmenu fastscan scanstay dmrmodem finevol volts novoiceid band220 selfflash
done
cached "snake: a whole board played to the end (without any other mod)" \
	env D878_SNAKE_FULL=1 "$PY" "$ROOT/patches/modbuild.py" snake
cached "mods uv --hw-aprs: tnc on board frames (no demod hooks)" \
	"$PY" -I "$ROOT/patches/modbuild.py" --hw-aprs tnc selfflash
uvii && check "modbuild refuses aprs_rx on an APRS-board radio (UVII)" sh -c "'$PY' -I '$ROOT/patches/modbuild.py' --model uvii aprs_rx 2>&1 | grep -q 'APRS board'"
uvii && cached "UVII model: map consistent; band-unlock sites, radio.py translation, flash.py model guard" \
	"$PY" -I "$ROOT/tools/test_models.py"
cached "selfflash: flasher emulated (USB + flash controller models, both bank1 page sizes)" \
	"$PY" "$ROOT/tools/selfflash.py" selftest
check "modbuild refuses capture+aprs_rx (same TIM6 hook)" sh -c "'$PY' -I '$ROOT/patches/modbuild.py' capture aprs_rx 2>&1 | grep -q 'either/or'"
flush
uvii || echo "  skip  (no D878UVII firmware; only needed to build for that model)"
fi

echo "offline tools"
check "everything cited is named (tools/check_names.py lists what isn't)" "$PY" "$ROOT/tools/check_names.py"
check "every tool is documented and findable (tools/find.py --check lists what isn't)" "$PY" "$ROOT/tools/find.py" --check
check "raminit: chanset option table -> Band width desc" sh -c \
	"'$PY' '$ROOT/tools/raminit.py' 200006f0 1 2>/dev/null | grep -q '200006f0 \[ 0\] 080a9680'"
check "radio.py --help" "$PY" "$ROOT/tools/radio.py" --help
check "flash.py --help" "$PY" "$ROOT/tools/flash.py" --help
check "txaudio.py --help" "$PY" "$ROOT/tools/txaudio.py" --help
check "scope.py --help" "$PY" "$ROOT/tools/scope.py" --help
check "afsk1200 reference decoder selftest" "$PY" -I "$ROOT/tools/afsk1200.py" --selftest
check "dmrmodem.py: packets, texts, TCP filter, sending rules (host code)" "$PY" "$ROOT/tools/dmrmodem.py" selftest
check "AIS reference codec selftest" "$PY" "$ROOT/tools/ais.py" --selftest
flush

echo "SCT3258 baseband (optional: update image from scripts/get_firmware.py --download sct)"
SCT_HEX=${D878_SCT_HEX:-$("$PY" -c "import sys; sys.path.insert(0, '$ROOT/tools'); import hcfg; print(hcfg.sct_fw_path())")}
if [ -f "$SCT_HEX" ]; then
	check "image decrypts; ciphers match the vendor's own code (emulated)" "$PY" "$ROOT/tools/sct_fwunpack.py" selftest "$SCT_HEX"
	check "zsp400asm.py: known words, CRC-16 in the emulator, firmware reassembled" "$PY" "$ROOT/tools/zsp400asm.py" selftest
	check "zsp400emu.py: firmware routines with known answers, the manual's examples" "$PY" "$ROOT/tools/zsp400_test.py" "$SCT_HEX"
	check "sct_run.py: boot the baseband with our code, in the emulator" "$PY" "$ROOT/tools/sct_run.py" rehearse
else
	flush; echo "  skip  (no SCT3258 update image; only needed to reverse engineer the baseband)"
fi
if curl -s -m3 "${D878_SCT_API:-http://127.0.0.1:8083/}program_info" >/dev/null 2>&1; then
	check "sct: scheduler decompiles with named globals" sh -c "'$ROOT/scripts/sct' main decr 1ef2 | grep -q tasks_pending_hi"
	check "sct: data xrefs by name" sh -c "'$ROOT/scripts/sct' main xrefs -w tasks_pending_hi | grep -q isr_audio_sample"
else
	flush; echo "  skip  (scripts/sct service not running)"
fi
flush

echo "harness API (scripts/ghidractl start)"
if curl -s -m3 "${D878_API:-http://127.0.0.1:8081/}program_info" >/dev/null 2>&1; then
	JOBS=1   # one live project, and apply_globals writes to it
	check "decompile shows named globals" sh -c "'$PY' '$ROOT/tools/decr.py' 0x08044cf2 | grep -q 'list_type != 0x11'"
	check "project names match annotations/names.txt" "$PY" - <<PYEOF
import sys; sys.path.insert(0, "$ROOT/tools")
import gh, hcfg
want = dict(l.split() for l in (hcfg.ANNOT / "names.txt").read_text().splitlines() if l.strip())
have = {f["address"]: f["name"] for f in gh.functions()}
miss = [a for a, n in want.items() if have.get(a) != n]
print(len(miss), "differ", miss[:5]); sys.exit(1 if miss else 0)
PYEOF
	check "function boundaries match annotations/functions.txt" "$PY" - <<PYEOF
import sys; sys.path.insert(0, "$ROOT/tools")
import gh, hcfg
want = {}
for l in (hcfg.ANNOT / "functions.txt").read_text().splitlines():
    if l.strip() and not l.startswith("#"):
        a, r = l.split(); want[a] = r
have, off = {}, 0
while True:
    d = gh.get("function_bodies", offset=off, limit=1000)
    for f in d["items"]:
        have[f["address"]] = ",".join("%s-%s" % tuple(x) for x in f["ranges"])
    if not d["has_more"]: break
    off += 1000
bad = [a for a in set(want) | set(have) if want.get(a) != have.get(a)]
print(len(bad), "differ", sorted(bad)[:5]); sys.exit(1 if bad else 0)
PYEOF
	check "xrefs to screen_id" sh -c "'$PY' '$ROOT/tools/ramref.py' 0x20000951 | grep -q ui_key_handler"
	check "xrefs.py by name: writers of aprs_rx_frame_ready" sh -c "'$PY' '$ROOT/tools/xrefs.py' -w aprs_rx_frame_ready | grep -q aprs_rx_frame_byte"
	check "trace.py: callers + named globals" sh -c "'$PY' '$ROOT/tools/trace.py' -q aprs_rx_frame_byte | grep -q 'bt_rx_line_byte' && '$PY' '$ROOT/tools/trace.py' -q aprs_rx_frame_byte | grep -q 'aprs_tx_holdoff'"
	check "apply_globals is live and matches globals.txt" sh -c "cd '$ROOT/tools' && '$PY' -c 'import gh; r=gh.apply_globals(); assert r[\"applied\"] > 80 and not r[\"removed\"], r'"
	check "callsweep finds at1846_write_reg(0x30,...)" sh -c "'$PY' '$ROOT/tools/callsweep.py' 0x0807A6FC | grep -q 'r0=0x30'"
else
	echo "  skip  (service not running)"
fi
flush
[ -n "$QUICK" ] && echo "(--quick: no firmware was built or emulated)"
[ $fail = 0 ] && echo "ALL PASSED" || echo "SOME CHECKS FAILED"
exit $fail
