#!/usr/bin/env python3
"""Run the virtual Play+ in bounded stages with snapshots.

usage: stage.py [--from SNAP] [--to SNAP] [--insns N] [--seconds S] [--ppf PPF]"""
import argparse
import collections
import hashlib
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import boot  # noqa: E402
from vplay import save_snapshot, load_snapshot  # noqa: E402

DEFAULT_PPF = os.path.join(HERE, '..', '..', 'PlayPlus_v1.3.0.ppf')


def cache_key(ppf, insns, sd_files):
    """what a boot from reset depends on: the image, how long, the card's files, the emulator's own code, VPLAY_* settings"""
    h = hashlib.sha256()

    def add(*parts):
        for p in parts:
            p = p if isinstance(p, bytes) else str(p).encode()
            h.update(len(p).to_bytes(8, 'little') + p)
    add(open(ppf, 'rb').read(), insns)
    for k in sorted(sd_files or {}):
        add(k, bytes(sd_files[k]))
    for n in sorted(os.listdir(HERE)):
        if n.endswith('.py'):
            add(n, open(os.path.join(HERE, n), 'rb').read())
    for k in sorted(os.environ):
        if k.startswith('VPLAY_') and k not in ('VPLAY_DIR', 'VPLAY_CACHE', 'VPLAY_NOTES'):
            add(k, os.environ[k])
    return h.hexdigest()[:24]


def note(name):
    """a file in this suite's folder for run_all.py: 'waiting' (alive, for another's boot), 'booted'"""
    d = os.environ.get('VPLAY_NOTES')
    if d:
        open(os.path.join(d, name), 'w').close()


def copy_card(a, b):
    """a card image, its holes kept"""
    import subprocess
    if subprocess.run(['cp', '--sparse=always', a, b], capture_output=True).returncode:
        shutil.copyfile(a, b)


def stage(ppf=DEFAULT_PPF, src=None, dst=None, insns=10**10, seconds=480, quiet=False, setup=None,
          sd_files=None, keep_sd=False):
    """keep_sd: boot from reset but keep the existing card image (a power cycle).
    VPLAY_CACHE=<dir> (run_all.py): the same boot from reset is made once; the others take a copy of its snapshot and of
    its card, so each suite still has a device and a card of its own. Not with setup / keep_sd / src: always booted."""
    cache = os.environ.get('VPLAY_CACHE')
    if not cache or not dst or src or setup or keep_sd:
        return boot_stage(ppf, src, dst, insns, seconds, quiet, setup, sd_files, keep_sd)
    import fcntl
    os.makedirs(cache, exist_ok=True)
    base = os.path.join(cache, cache_key(ppf, insns, sd_files))
    card = os.path.join(os.environ.get('VPLAY_DIR', boot.SCRATCH), 'sd.img')
    with open(base + '.lock', 'w') as lk:
        while True:
            try:
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                note('waiting')
                time.sleep(1)
        if not os.path.exists(base + '.ok'):
            vp, reason = boot_stage(ppf, None, dst, insns, seconds, quiet, None, sd_files, False)
            if reason is None:                       # (a boot that hung or ran out of time is nobody else's)
                shutil.copyfile(dst, base + '.snap')
                copy_card(card, base + '.img')
                open(base + '.ok', 'w').close()
            note('booted')
            return vp, reason
    os.makedirs(os.path.dirname(card), exist_ok=True)
    copy_card(base + '.img', card)
    shutil.copyfile(base + '.snap', dst)
    vp = boot.make(ppf, fresh=False)
    load_snapshot(vp, dst)
    print('shared boot', os.path.basename(base), flush=True)
    note('booted')
    return vp, None


def boot_stage(ppf, src, dst, insns, seconds, quiet, setup, sd_files, keep_sd):
    vp = boot.make(ppf, fresh=src is None and not keep_sd, sd_files=sd_files)
    if src:
        load_snapshot(vp, src)
    if setup:
        setup(vp)
    names = boot.fnnames()
    pcs = []
    t0 = time.time()

    def chunk(v):
        pcs.append(v.pc())
        if len(pcs) % 500 == 0 and not quiet:
            c = collections.Counter(names(p) for p in pcs[-500:])
            spi = {b: len(s.log) for b, s in v.spi.items() if s.log}
            print(f'  {v.icount / 1e6:7.0f}M {v.ms:6}ms {time.time() - t0:4.0f}s ' +
                  ', '.join(f'{n}:{k}' for n, k in c.most_common(3)) + f' spi={spi} sd={v.card.reads}/{v.card.writes}',
                  flush=True)
        if boot.detect_hang(pcs):
            v.stopped = v.stopped or f'hang {v.pc():#x}'
        if time.time() - t0 > seconds:
            v.stopped = v.stopped or 'time budget'

    vp.run(insns, on_chunk=chunk)
    print(f'stopped: {vp.stopped} at {vp.icount / 1e6:.0f}M insns, {vp.ms} ms; sd r/w {vp.card.reads}/{vp.card.writes}')
    reason = vp.stopped
    if reason and reason.startswith('hang'):
        vp.stopped = None
        boot.report(vp)
    if dst:
        vp.stopped = None
        save_snapshot(vp, dst)
        print('saved', dst)
    return vp, reason


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--from', dest='src')
    ap.add_argument('--to', dest='dst')
    ap.add_argument('--insns', type=int, default=10**10)
    ap.add_argument('--seconds', type=int, default=480)
    ap.add_argument('--ppf', default=DEFAULT_PPF)
    a = ap.parse_args()
    stage(a.ppf, a.src, a.dst, a.insns, a.seconds)
