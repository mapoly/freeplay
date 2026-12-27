#!/usr/bin/env python3
"""The VAP's and WTFM's own mod matrix on the envelopes: Amp / Filter / Wave Env Sustain, Filter Env Decay (hooks.c
syn_voice), on the virtual Play+. In stock those four targets do nothing: the matrix is added after the envelopes ran.

Synth 1 (VAP) and Synth 3 (WTFM), a held note, the synth's own output compared sample by sample. With FreePlay's two
hooks put back to stock (the `bl`s, in the emulator) each of the four leaves the sound as it was; with them each changes
it, from every source. What must not change: a patch without one of the four sounds as stock's to the bit, so does an
amount of 0, and the knobs' own values are back after each block. Sustain stays in 0..1 and decay above 0 at any amount, no
step from block to block, two slots on one target add up, the voices of a chord keep their own source values, and a
released note ends.

usage: vdev_synthmx.py <patched.ppf> [--snap BOOT.snap] [--part vap,wtfm]   (exit status 0 = all pass)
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

PARTS = ('vap', 'wtfm')
SYNTHMGR, SLOT_SIZE, SLOT_PATCH = 0x20018c18 + 0x270c, 0x438, 0x0c
SCRATCH = 0x81fff200          # SDRAM scratch, as vdev_synthrand
SYN_OBJ, SYN_IN = 0x20042390, 0x600ddf45   # the synths' input: {type 4 on / 5 off, ch, note @6, vel @7}
CB_INPUT = 0x6010f37c         # the mixer's per-input callback: r0 = the input's left side, r3 = the input
ENV_RUN = 0x266c              # an envelope's block (ITCM): r0 = envelope (+0x4c sustain's, +0x50 decay's destination), r2 = matrix
LFO1 = 3
# slot, the matrix's place in a voice, the voice's `bl` and stock's bytes, targets, Env 2's audible target, a stock target
ENG = {
    'vap': dict(slot=0, mx=0x28c, bl=0x60131600, veneer=0x60131618, ret=0x6c2c, wave=8, cutoff=3, voices=3,
                dst={'Amp Env Sustain': 4, 'Filter Env Sustain': 5, 'Wave Env Sustain': 6, 'Filter Env Decay': 10}),
    'wtfm': dict(slot=2, mx=0x298, bl=0x60149810, veneer=0x60149828, ret=0x5248, wave=1, cutoff=8, voices=1,
                 dst={'Amp Env Sustain': 9, 'Filter Env Sustain': 10, 'Wave Env Sustain': 11, 'Filter Env Decay': 13}),
}
SOURCES = ('Amp Env', 'Env 1', 'Env 2', 'LFO 1', 'LFO 2')


def bl_bytes(at, to):
    o = to - (at + 4)
    s, i1, i2 = (o >> 24) & 1, (o >> 23) & 1, (o >> 22) & 1
    return struct.pack('<HH', 0xf000 | s << 10 | (o >> 12) & 0x3ff, 0xd000 | (1 - (i1 ^ s)) << 13 | (1 - (i2 ^ s)) << 11 | (o >> 1) & 0x7ff)


class Synth:
    def __init__(self, d, snap, eng):
        import hle
        self.d, self.vp, self.mu, self.snap, self.g = d, d.vp, d.vp.mu, snap, ENG[eng]
        hle.enable_audio(self.vp)
        self.rec, self.env, self.mats = [], [], []
        self.watch = False
        self.mu.hook_add(UC_HOOK_CODE, self._out, None, CB_INPUT, CB_INPUT + 1)
        self.mu.hook_add(UC_HOOK_CODE, self._env, None, ENV_RUN, ENV_RUN + 1)
        self.fixed = bytes(self.mu.mem_read(self.g['bl'], 4))
        r, p = self.vp.r32, self.patch()
        meta = self.vp.call_fn(r(r(p) + 0x50), p)
        self.ids = {}
        for sc in range(r(meta + 0x50), r(meta + 0x54), 0x48):
            for it in range(r(sc + 0x3c), r(sc + 0x40), 8):
                k = r(it + 4)
                if r(it) == 0 or k < (r(meta + 4) - r(meta)) // 0x38:
                    if k < 128:
                        self.ids[f'{self.text(sc)}/{self.text(r(meta) + k * 0x38)}'] = k

    def text(self, a):
        n = self.vp.r32(a + 4)
        return bytes(self.mu.mem_read(self.vp.r32(a), n)).decode('latin1') if 0 < n < 64 else ''

    def patch(self):
        return self.vp.r32(SYNTHMGR + self.g['slot'] * SLOT_SIZE + SLOT_PATCH)

    def _out(self, mu, addr, size, _):
        if mu.reg_read(A.UC_ARM_REG_R3) & 0xff == 8 + self.g['slot']:
            self.rec.append(bytes(mu.mem_read(mu.reg_read(A.UC_ARM_REG_R0), 256)))

    def _env(self, mu, addr, size, _):               # a voice's first envelope: what the four targets hold now
        if not self.watch or mu.reg_read(A.UC_ARM_REG_LR) & ~1 != self.g['ret']:
            return
        m = mu.reg_read(A.UC_ARM_REG_R2)
        if m not in self.mats:
            self.mats.append(m)
        dst = self.vp.r32(m + 0x18)
        self.env.append((m, [struct.unpack('<128e', bytes(mu.mem_read(self.vp.r32(dst + 12 * i + 8), 256)))
                             for i in self.g['dst'].values()]))

    def set(self, name, v):
        p = self.patch()
        self.mu.mem_write(SCRATCH, struct.pack('<f', v))
        self.vp.call_fn(self.vp.r32(self.vp.r32(p) + 0x10), p, self.ids[name], SCRATCH, 0)

    def note(self, on, n=48):
        self.mu.mem_write(SCRATCH, struct.pack('<IBBBB', 4 if on else 5, self.g['slot'], 0, n, 100 if on else 0))
        self.vp.call_fn(SYN_IN, SYN_OBJ, SCRATCH)

    def start(self, sets, stock=False):              # the same state every time: the boot's, then the patch
        from vplay import load_snapshot
        load_snapshot(self.vp, self.snap)
        self.vp._audio_acc, self.vp.audio_blocks = 0.0, 0
        self.mu.mem_write(self.g['bl'], bl_bytes(self.g['bl'], self.g['veneer']) if stock else self.fixed)
        self.mu.ctl_remove_cache(self.g['bl'] & ~0xf, (self.g['bl'] & ~0xf) + 0x20)
        self.d.s.run_ms(20)
        for e in ('Amp Envelope', 'Envelope 1', 'Envelope 2'):
            self.set(e + '/Decay', .08)
            self.set(e + '/Sustain', .5)
        self.set('Filter/Env Amt', .5)
        self.route(2, 2, self.g['wave'], 1)          # slot 2: Env 2 (the wave envelope) heard as pitch
        for f in sets:
            f()
        self.d.s.run_ms(30)
        self.rec.clear(), self.env.clear(), self.mats.clear()

    def route(self, slot, src, dst, amt):
        for n, v in (('Src', src), ('Dest', dst), ('Amt', amt)):
            self.set(f'Modulation/{n} {slot}', v)

    def play(self, *routes, stock=False, ms=200):
        self.start([lambda r=r: self.route(*r) for r in routes], stock)
        self.note(1)
        self.d.s.run_ms(ms)
        return b''.join(self.rec)

    def knobs(self):                                 # the four targets' own values, per voice
        r = self.vp.r32
        return [[struct.unpack('<f', self.mu.mem_read(r(m + 0x18) + 12 * i, 4))[0] for i in self.g['dst'].values()] for m in self.mats]

    def kept(self, dst):                             # each voice's kept source value of the slot on dst
        r, o = self.vp.r32, []
        for m in self.mats:
            o += [struct.unpack('<f', self.mu.mem_read(q, 4))[0] for q in range(r(m + 0xc), r(m + 0x10), 0x18)
                  if r(q + 8) == dst and struct.unpack('<f', self.mu.mem_read(q + 12, 4))[0] != 0]
        return o


def differs(a, b):
    """the difference's level, part of b's"""
    n = min(len(a), len(b)) // 2
    x, y = struct.unpack(f'<{n}h', a[:2 * n]), struct.unpack(f'<{n}h', b[:2 * n])
    e = sum(v * v for v in y)
    return (sum((p - q) ** 2 for p, q in zip(x, y)) / e) ** 0.5 if e else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('ppf')
    ap.add_argument('--snap')
    ap.add_argument('--part', default=','.join(PARTS))
    a = ap.parse_args()
    parts = a.part.split(',')
    if set(parts) - set(PARTS):
        ap.error(f'--part: {", ".join(PARTS)}')
    work = os.environ.setdefault('VPLAY_DIR', os.path.join('/tmp', 'vplay-synthmx'))
    os.makedirs(work, exist_ok=True)
    snap = a.snap or os.path.join(work, os.path.basename(a.ppf) + '.boot.snap')
    if not os.path.exists(snap):
        boot_snapshot(a.ppf, snap)
    results = []

    def check(name, ok, detail=''):
        results.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'} {name}" + (f': {detail}' if detail and not ok else ''), flush=True)

    d = Device(a.ppf, snap)
    for eng in parts:
        s, g, E = Synth(d, snap, eng), ENG[eng], eng.upper()
        if s.fixed == bl_bytes(g['bl'], g['veneer']):
            check(f'{E}: the voice\'s call goes to FreePlay', False, s.fixed.hex())
            continue
        dry = s.play()
        check(f'{E}: a held note sounds, the same each time', any(dry) and s.play() == dry)
        check(f'{E}: a patch without the four targets sounds as stock\'s to the bit', s.play(stock=True) == dry)
        cut = (1, LFO1, g['cutoff'], 1)
        check(f'{E}: ... LFO 1 on Filter Cutoff too', s.play(cut) == s.play(cut, stock=True) != dry)
        for n, i in g['dst'].items():
            st, fx = differs(s.play((1, LFO1, i, 1), stock=True), dry), differs(s.play((1, LFO1, i, 1)), dry)
            check(f'{E}: LFO 1 -> {n} changes the sound (stock: nothing)', st == 0 and fx > .01, f'stock {st:.3f}, FreePlay {fx:.3f}')
        amp, dec = g['dst']['Amp Env Sustain'], g['dst']['Filter Env Decay']
        for k, n in enumerate(SOURCES):
            if k != LFO1:
                x = differs(s.play((1, k, amp, 1)), dry)
                check(f'{E}: {n} -> Amp Env Sustain changes the sound', x > .01, f'{x:.3f}')
        check(f'{E}: amount 0: as without it', s.play((1, LFO1, amp, 0)) == dry)

        one, two, both = (differs(s.play(*r), dry) for r in (((1, 0, amp, .4),), ((1, 0, amp, .8),), ((1, 0, amp, .4), (3, 0, amp, .4))))
        check(f'{E}: two slots on one target add up', one < both and abs(both - two) < .02 * two, f'{one:.3f} {two:.3f} {both:.3f}')

        s.watch = True
        for amt in (4, -4):
            s.play((1, LFO1, amp, amt), (3, LFO1, g['dst']['Filter Env Sustain'], amt), (4, LFO1, g['dst']['Wave Env Sustain'], amt),
                   (5, LFO1, dec, amt), ms=260)
            v = [list(zip(*[(min(b), max(b)) for b in e])) for _, e in s.env]
            lo, hi = ([f(x[j][k] for x in v) for k in range(4)] for f, j in ((min, 0), (max, 1)))
            check(f'{E}: amount {amt}: sustain in 0..1, decay above 0', min(lo[:3]) >= 0 and max(hi[:3]) <= 1.0001 and lo[3] > 0 and
                  hi[0] - lo[0] > .5, f'{lo} {hi}')
            kn = s.knobs()
            check(f'{E}: ... the knobs\' own values are back', kn and all(abs(x - y) < 1e-6 for q in kn for x, y in zip(q, (.5, .5, .5, .08))), str(kn))
        s.play((1, LFO1, amp, 1), ms=260)
        m = s.mats[0]
        b = [e[0] for o, e in s.env if o == m]
        jump = max(abs(q[0] - p[-1]) for p, q in zip(b[2:], b[3:]))
        step = max(abs(y - x) for p in b[2:] for x, y in zip(p, p[1:]))
        check(f'{E}: sustain glides: no step from block to block', max(map(max, b)) - min(map(min, b)) > .2 and jump <= step + .003, f'jump {jump:.4f} step {step:.4f}')

        s.start([lambda: s.route(1, 0, amp, -1)])    # a chord, its notes 40 ms apart: each voice's own amp envelope
        for n in (48, 55, 60)[:g['voices']]:
            s.note(1, n)
            s.d.s.run_ms(40)
        kept = s.kept(amp)
        check(f'{E}: {"each voice of a chord keeps its own source value" if g["voices"] > 1 else "the voice keeps its source value"}',
              len(kept) == g['voices'] and len({round(x, 4) for x in kept}) == g['voices'] and all(0 < x <= 1.0001 for x in kept), str(kept))
        s.start([lambda: s.set('Amp Envelope/Release', .03), lambda: s.route(1, LFO1, amp, 4), lambda: s.route(3, 0, amp, 4)])
        s.note(1)
        s.d.s.run_ms(120)
        s.note(0)
        s.d.s.run_ms(220)
        check(f'{E}: a released note ends', any(b''.join(s.rec[:20])) and max(map(abs, struct.unpack('<128h', s.rec[-1]))) < 8)
        s.watch = False
    print(f'{sum(results)}/{len(results)} passed')
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
