#!/usr/bin/env python3
"""LFO -> a synth's Pan on the virtual Play+ (mod.c cfw_mod_mix, lfoui.c).

Track 9 (Synth 1) with a trig, no sample track sounding. Without a mapping the synth's two sides are the same and the
mixer's gains stock's. The LFO key on the synth track's home opens the LFO page on "Synth 1"; Map held + the Volume knob
maps Pan (+50), the knob goes on setting it; another knob says "Synths: Pan only" and maps nothing. Playing: the sides
swing apart both ways, the mixer's own gains are untouched after each block, no block's edge jumps, the other inputs
stay. The select pads: a sample track's goes back to that track, the synth's to Pan. The Matrix: only Pan is lit and
takes an amount. The settings file: the amount, its tag, the size as before; Open brings it back, junk from an old file in
its place is no amount. Unmapped: both sides the same again.

usage: vdev_synthpan.py <patched.ppf> [--snap BOOT.snap] [--out DIR]   (exit status 0 = all pass)
"""
import argparse
import os
import struct
import sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'vdev'))
sys.path.insert(0, HERE)
from unicorn import UC_HOOK_CODE  # noqa: E402
import unicorn.arm_const as A  # noqa: E402
from vdev_slice import Device, boot_snapshot  # noqa: E402
from vdev_sliceview import link_symbol  # noqa: E402
import boards  # noqa: E402

TOP, BOT, KEY_BANK, BACK, PLAY, SHIFT = 0, 3, 2, 7, 8, 10
K_VOL, K_FILTER = 6, 11
MIXER = 0x20041264            # Play+ 1.3.0's mixer object: gains left + 0x1c, right + 0x48, 16.16, 11 inputs
CB_INPUT = 0x6010f37c         # its per-input callback: r0 / r1 = the input's sides after the gains, r3 = the input
O_AMT, O_CX = 52, 812         # struct mod_save: amt, cx
O_TAG, O_SPAN, SAVE_SIZE = O_CX + 124 * 4, O_CX + 125 * 4, 2376
TAG = 0x4e415053


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('ppf')
    ap.add_argument('--snap')
    ap.add_argument('--out')
    a = ap.parse_args()
    work = os.environ.setdefault('VPLAY_DIR', os.path.join('/tmp', 'vplay-synthpan'))
    out = a.out or os.path.join(work, 'shots')
    os.makedirs(out, exist_ok=True)
    snap = a.snap or os.path.join(work, os.path.basename(a.ppf) + '.boot.snap')
    if not os.path.exists(snap):
        boot_snapshot(a.ppf, snap)
    results = []

    def check(name, ok, detail=''):
        results.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'} {name}" + (f': {detail}' if detail and not ok else ''), flush=True)

    import hle
    import sdcard
    d = Device(a.ppf, snap)
    s, vp = d.s, d.vp
    hle.enable_audio(vp)
    sym_save, sym_bg = link_symbol(a.ppf, 'cfw_mod_save_data'), link_symbol(a.ppf, 'cfw_mod_touch')

    def save():
        return bytes(vp.mu.mem_read(vp.call_fn(sym_save), SAVE_SIZE))

    def span():                                      # LFO 1..4 x Synth 1..3
        return struct.unpack('<12b', save()[O_SPAN:O_SPAN + 12])

    def gains():
        return bytes(vp.mu.mem_read(MIXER + 0x1c, 0x58))
    rec = []

    def on_input(mu, addr, size, _):
        i = mu.reg_read(A.UC_ARM_REG_R3) & 0xff
        if i == 8:
            rec.append(tuple(struct.unpack('<128h', bytes(mu.mem_read(mu.reg_read(r), 256)))
                             for r in (A.UC_ARM_REG_R0, A.UC_ARM_REG_R1)))
    vp.mu.hook_add(UC_HOOK_CODE, on_input, None, CB_INPUT, CB_INPUT + 1)

    def play(ms):
        del rec[:]
        s.tap(PLAY, hold_ms=40, after_ms=ms)
        s.tap(PLAY, hold_ms=40, after_ms=200)
        return list(rec)

    def rms(v):
        return (sum(x * x for x in v) / len(v)) ** 0.5

    def ratios(bl):                                  # per sounding block: right's part of the level, 0 .. 1
        return [r / (l + r) for l, r in ((rms(x), rms(y)) for x, y in bl) if l + r > 60]

    def bank():
        vp.inputs.button(SHIFT, 0)
        s.run_ms(60)
        s.tap(KEY_BANK, after_ms=200)
        vp.inputs.button(SHIFT, 1)
        s.run_ms(200)

    s.run_ms(300)
    bank()                                           # tracks 9..16
    s.pad(0, 19, hold_ms=40, after_ms=200)           # track 9: Synth 1
    for c in (0, 4, 8, 12):
        s.pad(0, c, hold_ms=40, after_ms=120)
    stock = gains()
    bl = play(900)
    dry = ratios(bl)
    check('unmapped: the synth sounds, both sides the same', len(dry) > 20 and all(abs(x - 0.5) < 0.01 for x in dry),
          f'{len(dry)} {min(dry, default=0):.3f}..{max(dry, default=0):.3f}')
    check('unmapped: the mixer\'s gains are stock\'s', gains() == stock)

    s.run_ms(400)
    s.tap(BACK, after_ms=300)
    s.tap(TOP, after_ms=900)                         # the home's LFO key
    txt = d.texts()
    s.shot(os.path.join(out, 'lfo_synth.png'))
    check('the LFO key on a synth track opens the LFO page on Synth 1', 'LFO' in txt and 'Synth 1' in txt, str(txt))

    def mapped(knob, turn=0):                        # Map held, the knob touched (and turned)
        vp.inputs.button(BOT, 0)
        s.run_ms(80)
        vp.inputs.touch(knob, 0)
        s.run_ms(80)
        if turn:
            s.knob(knob, turn, after_ms=80)
        t = d.texts()
        vp.inputs.touch(knob, 1)
        s.run_ms(80)
        vp.inputs.button(BOT, 1)
        s.run_ms(200)
        return t
    amt0 = save()[O_AMT:O_AMT + 448]
    mapped(K_FILTER, 3)
    check('another knob maps nothing on a synth', not any(span()) and save()[O_AMT:O_AMT + 448] == amt0, str(span()))
    mapped(K_VOL)
    check('Map + the Volume / Pan knob: Pan at 50', span() == (50,) + (0,) * 11, str(span()))
    mapped(K_VOL, 50)
    check('... turned: 100; no sample track\'s amount changed', span() == (100,) + (0,) * 11 and save()[O_AMT:O_AMT + 448] == amt0, str(span()))

    bl = play(2600)                                  # LFO 1: a sine at 1.6 Hz (rate 40)
    r = ratios(bl)
    check('mapped: the synth swings to both sides', len(r) > 60 and min(r) < 0.1 and max(r) > 0.9,
          f'{len(r)} {min(r, default=0):.2f}..{max(r, default=0):.2f}')
    big = max((max(abs(y[k + 1] - y[k]) for k in range(127)) for x in bl for y in x), default=0)
    edge = max((abs(q[c][0] - p[c][-1]) for p, q in zip(bl, bl[1:]) for c in (0, 1)), default=0)
    check('no jump at a block\'s edge larger than inside the sound', edge <= big * 1.1 + 4, f'edge {edge} inside {big}')
    check('the mixer\'s own gains are put back', gains() == stock)

    s.pad(2, 19, hold_ms=60, after_ms=300)           # tracks 9..16 on the grid: track 11, whatever it plays
    bank_txt = d.texts()
    s.pad(0, 19, hold_ms=60, after_ms=300)
    check('its select pad: Synth 1 again', 'Synth 1' in d.texts(), f'{bank_txt} {d.texts()}')
    s.tap(BOT, after_ms=500)                         # MAP tapped: the Matrix
    s.shot(os.path.join(out, 'matrix_synth.png'))
    s.knob(5, -40, after_ms=200)                     # its Pan cell
    s.knob(K_FILTER, 10, after_ms=200)
    check('the Matrix: the Pan knob sets it, Filter\'s does nothing', span()[0] == 60 and save()[O_AMT:O_AMT + 448] == amt0, str(span()))
    s.pad(2, 5, hold_ms=60, after_ms=200)            # a pad of the Pan block (row 2, first destination): off, on again
    off = span()[0]
    s.pad(2, 5, hold_ms=60, after_ms=200)
    check('the Matrix pads: Pan off and on (50)', (off, span()[0]) == (0, 50), f'{off} {span()}')

    s.run_ms(2500)                                   # the settings file
    want = span()
    ws = sdcard.read_file(vp.card.path, '/workspace/cfwMod')
    f = ws[32:] if ws else b''
    check('saved with the project: tag and amounts, the size as before', len(f) == SAVE_SIZE and
          struct.unpack('<I', f[O_TAG:O_TAG + 4])[0] == TAG and struct.unpack('<12b', f[O_SPAN:O_SPAN + 12]) == want,
          f'{len(f)} {f[O_TAG:O_SPAN + 12].hex()}')
    proj = vp.r32(vp.profile['app'] + boards.of(vp).APP_PATMGR)
    vp.mu.mem_write(proj + 0xe4, b'/Projects\0')

    def as_stock(nm, op):                            # stock's Open (0) / Save (1) of a project, as vdev_mod
        vp.mu.mem_write(proj + 0x2c, nm.encode().ljust(32, b'\0'))
        vp.w32(proj + 0x18, op)
        s.run_ms(2500)
    as_stock('PanA', 1)
    as_stock('NoFile', 0)
    check('another project: no synth amounts', not any(span()), str(span()))
    as_stock('PanA', 0)
    check('opened again: the amounts back', span() == want, str(span()))
    import flows                                     # (the LFO page closed: it marks what it shows as in use)
    s.tap(BACK, after_ms=300)                        # the Matrix -> the LFO view
    check('Back leaves the LFO page', flows.close_menu(s))
    p = vp.call_fn(sym_save)                         # an older file's leftovers there: no tag
    vp.mu.mem_write(p + O_TAG, struct.pack('<I12b', 0x01020304, *([77] * 12)))
    vp.call_fn(sym_bg)
    s.run_ms(2500)
    pf = sdcard.read_file(vp.card.path, '/Projects/cfwMod.PanA')
    check('(the leftovers are in the file, without the tag)', pf is not None and
          pf[O_TAG:O_SPAN + 12] == struct.pack('<I12b', 0x01020304, *([77] * 12)), pf and pf[O_TAG:O_SPAN + 12].hex())
    as_stock('NoFile', 0)
    as_stock('PanA', 0)
    check('an older file\'s leftovers in their place: no amounts', not any(span()), str(span()))
    r = ratios(play(900))
    check('nothing mapped any more: both sides the same', len(r) > 20 and all(abs(x - 0.5) < 0.01 for x in r),
          f'{len(r)} {min(r, default=0):.3f}..{max(r, default=0):.3f}')
    print(f'{sum(results)}/{len(results)} passed')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
