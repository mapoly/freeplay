#!/usr/bin/env python3
"""The full regression: every vdev suite on each board's built image, a fresh VPLAY_DIR per suite, N at a time.
Writes <work>/summary.txt (one line per suite: PASS / FAIL, its "n/m passed" line, minutes) and each suite's log.
usage: run_all.py <work dir> [--jobs N] [--boards playplus-1.3.0,play-1.6.0,play-1.6.0-k66] [--only a,b] [--skip a,b]
                  [--changed mod.c,lfoui.c] [--no-share] [--images DIR] [--resume]
--changed: only the suites for these source files (RELATED), while working; before flashing or releasing, run them all.
Suites that boot the same image with the same card share one boot (stage.py VPLAY_CACHE, in <work>/_boot); --no-share: each
its own. A suite runs without a terminal and is stopped when it does nothing for IDLE_S (a prompt nobody sees).
--jobs: by default the processor's cores + 2 (measured on 8 cores / 16 threads: 12 at once 9 % more than 8, 14 no more).
(--resume: not the suites with a PASS in <work>/summary.txt; DIR/<board>/<output .ppf>, default cfw/build: dev builds stay in a scratch dir)
Not run here: vdev_audio / vdev_svfaudio / latency / emu_slice (tools, no pass / fail), lld_crosscheck (build tool),
vdev_slice / vdev_sliceview (the suites' shared Device and helpers), vdev_measure (the timing images).
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CFW = os.path.dirname(HERE)
PY = os.path.join(CFW, '..', '.venv', 'bin', 'python')
COMMON = ['bootanim', 'fwpage', 'browser', 'chrome', 'colors', 'decimate', 'delproj', 'projdir', 'export', 'midifx', 'masterfx', 'midiviews', 'mod', 'packs', 'pages', 'patcol', 'scale', 'fill', 'chance', 'chance_deep', 'bounds', 'trigless', 'iso',
          'perform', 'rnd', 'rowmenus', 'safestart', 'screen', 'shift', 'slicer',
          'startend', 'stream', 'streamplay', 'stereo', 'longname', 'busy', 'loadfast', 'drivetype', 'tap', 'tcol', 'preview', 'smpview', 'stockaudio', 'stockmidi', 'stockleds', 'stockfiles', 'menutree', 'svfclick', 'reverb',
          'noext', 'noextaudio', 'uikit']
PLAYPLUS = ['synthpan', 'synthmx', 'patchsw', 'synthrand', 'synthed', 'usbaudio', 'usbhw', 'patchedit', 'shiftside', 'heap']
PLAY_RT = ['usbaudio', 'usbdev', 'usbhw', 'heap']  # the Play RT image: FreePlay's USB audio device
PLAY_K66 = ['usbaudio', 'usbk66', 'usbhw']  # the K66 image: its stereo USB audio (usbk66.c)

SPLIT = {'mod': ['1,2', '3', '3b', '4', '5', '7b,8'], 'synthmx': ['vap', 'wtfm']}  # vdev_mod.py --part: side by side, together the whole suite
IDLE_S = 300        # no processor time for this long: stuck
LIMIT_S = 7200      # the longest a suite may take (the whole of vdev_mod.py: 71 min with others beside it)
# minutes a suite takes beside others (2026-12-26): the long ones start first, so that none is left over at the end
MINUTES = {'chance_deep': 51, 'screen': 49, 'projdir': 45, 'svfclick': 40, 'usbhw': 39, 'slicer': 38, 'streamplay': 37,
           'stream': 38, 'reverb': 36, 'chrome': 31, 'longname': 29, 'pages': 28, 'decimate': 27, 'stockfiles': 26,
           'stockaudio': 24, 'bounds': 22, 'noextaudio': 22, 'usbaudio': 21, 'drivetype': 21, 'midifx': 21, 'stockleds': 20,
           'loadfast': 20, 'busy': 19, 'chance': 18, 'mod/4': 25, 'mod/3': 20, 'mod/3b': 15, 'mod/5': 15}
SMOKE = ['safestart', 'noext', 'pages']                # with every --changed
LFO, STREAM, CHANCE = ['mod', 'synthpan', 'iso', 'trigless'], ['stream', 'streamplay', 'longname', 'loadfast', 'stereo', 'preview'], \
    ['chance', 'chance_deep', 'bounds', 'trigless', 'fill']
# source file -> its suites. A file not here (hooks.c, slice.h, home.c, a target's files ...) reaches everything: all suites
RELATED = {
    'mod.c': LFO + ['delproj', 'scale', 'slicer', 'projdir'], 'lfoui.c': LFO + ['chrome'], 'ccpreset.c': ['mod', 'midiviews'],
    'chance.c': CHANCE + ['patcol'], 'fill.c': ['fill', 'chance'], 'iso.c': ['iso', 'mod'], 'scale.c': ['scale', 'mod', 'midifx'],
    'midifx.c': ['midifx', 'midiviews', 'stockmidi'], 'browser.c': ['browser', 'heap', 'packs', 'preview'],
    'delproj.c': ['delproj', 'projdir'], 'firmware.c': ['fwpage', 'bootanim'], 'bootanim.c': ['bootanim', 'fwpage'],
    'colors.c': ['colors', 'patcol', 'perform', 'stockleds', 'tcol'], 'tcol.c': ['tcol', 'colors', 'stockleds'],
    'patchedit.c': ['patchedit', 'synthed', 'patchsw', 'synthrand'], 'patchsw.c': ['patchsw', 'synthed', 'synthpan'],
    'synthed.c': ['synthed', 'synthmx', 'patchedit', 'synthrand'], 'synthrand.c': ['synthrand', 'synthed', 'rnd'], 'rnd.c': ['rnd', 'synthrand'],
    'reverb.c': ['reverb', 'stockaudio', 'noextaudio', 'masterfx'], 'svf.c': ['svfclick', 'decimate', 'drivetype', 'stockaudio', 'shift'],
    'saver.c': ['screen', 'chrome'], 'settings.c': ['screen', 'rowmenus'], 'menu.c': ['rowmenus', 'masterfx', 'chrome', 'menutree'],
    'slicer.c': ['slicer', 'startend', 'smpview'], 'sliceview.c': ['slicer', 'smpview'], 'startend.c': ['startend', 'slicer', 'smpview'],
    'stream.c': STREAM + ['slicer', 'heap', 'stockfiles'], 'streamk.c': STREAM, 'tap.c': ['tap'],
    'usbaudio.c': ['usbaudio', 'usbhw'], 'usbdev.c': ['usbdev', 'usbaudio', 'usbhw', 'screen'], 'usbk66.c': ['usbk66', 'usbaudio', 'usbhw', 'screen'],
}


def related(names):
    """--changed: the suites for these source files; None: all of them (a file that reaches everything)"""
    out = set(SMOKE)
    for n in names:
        n = os.path.basename(n.strip())
        m = re.fullmatch(r'vdev_(\w+)\.py', n)
        if m:
            out.add(m[1])
        elif n in RELATED:
            out.update(RELATED[n])
        else:
            print(f'{n}: reaches everything (or not known): every suite')
            return None
    return out


def group(suite):
    """the suites that wait for one's boot rather than each hold a place in the queue: the plain boot (no files on the
    card), and a split suite's parts"""
    s = suite.split('/')[0]
    if s in SPLIT:
        return s
    p = os.path.join(HERE, f'vdev_{s}.py')
    return 'plain' if os.path.exists(p) and re.search(r'boot_snapshot\((a\.)?ppf, snap\)', open(p).read()) else None


def cpu(sid):
    """processor time of every process of a session (a suite and what it started), clock ticks"""
    t = 0
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                f = open(f'/proc/{p}/stat').read().rpartition(')')[2].split()
            except OSError:
                continue
            if int(f[3]) == sid:
                t += int(f[11]) + int(f[12])
    return t


def run(cmd, log, env, limit, notes):
    """a command in a session of its own, no terminal (mtools asks on /dev/tty): its exit status, or 'timeout' / 'stuck'"""
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env, cwd=CFW, start_new_session=True)
    t0 = seen = time.time()
    last, waiting = -1, os.path.join(notes, 'waiting')
    try:
        while True:
            try:
                return p.wait(5)
            except subprocess.TimeoutExpired:
                pass
            now, c = time.time(), cpu(p.pid)
            if c < last or last < 0 or c - last >= 20:  # (0.2 s of work: a poll loop alone is not work; less: a process of it ended)
                seen, last = now, c
            if os.path.exists(waiting) and now - os.path.getmtime(waiting) < 10:
                seen = now                           # waiting for a shared boot
            if now - t0 > limit or now - seen > IDLE_S:
                return 'timeout' if now - t0 > limit else 'stuck'
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()


def tree(board):
    """the stock menu tree menutree compares with (the Play's: RT = K66)"""
    return os.path.join(CFW, '..', 'docs', f"menu_tree_{'playplus' if board.startswith('playplus') else 'play'}_stock.json")


def job(work, board, ppf, suite, share=True):
    d = os.path.join(work, board, suite.replace('/', '_').replace(',', '_'))
    os.makedirs(d, exist_ok=True)
    for n in ('waiting', 'booted'):
        if os.path.exists(os.path.join(d, n)):
            os.remove(os.path.join(d, n))
    env = dict(os.environ, VPLAY_DIR=d, VPLAY_PROFILE={'play-1.6.0': 'play-1.6.0-rt'}.get(board, board),
               VPLAY_NOTES=d, PYTHONUNBUFFERED='1')
    if share:
        env['VPLAY_CACHE'] = os.path.join(work, '_boot')
    log = os.path.join(d, 'log.txt')
    t0 = time.time()
    with open(log, 'w') as f:
        if suite == 'menutree':
            snap = os.path.join(d, 'boot.snap')
            cmds = [[PY, '-c', f'import sys; sys.path[:0]=[{HERE!r}, {os.path.join(CFW, "vdev")!r}]; '
                     f'from vdev_slice import boot_snapshot; boot_snapshot({ppf!r}, {snap!r})'],
                    [PY, os.path.join(HERE, 'vdev_menutree.py'), 'walk', ppf, '--snap', snap, '--out',
                     os.path.join(d, 'tree.json')],
                    [PY, os.path.join(HERE, 'vdev_menutree.py'), 'diff',
                     tree(board), os.path.join(d, 'tree.json')]]
        else:
            # noextaudio: the stock-audio cases with the appended records missing (vdev_noext.py: the rest of that state)
            script = {'noextaudio': 'stockaudio'}.get(suite, suite)
            if suite == 'noextaudio':
                env['VPLAY_DROP_APPENDED'] = '1'
            script, _, part = script.partition('/')
            cmds = [[PY, os.path.join(HERE, f'vdev_{script}.py'), ppf] + (['--part', part] if part else [])]
        rc = 0
        for c in cmds:
            try:
                rc = run(c, f, env, LIMIT_S * (2 if env.get('CFW_COV_DIR') else 1), d)
            except OSError as e:  # (could not start it, e.g. the interpreter gone: a FAIL, never a silent loss)
                rc = f'not started: {e}'[:80]
                f.write(f'FAIL {rc}\n')
            if rc != 0:
                break
    txt = open(log, errors='replace').read()
    m = re.findall(r'(\d+)/(\d+) (?:passed|pass)', txt)
    if rc in ('timeout', 'stuck'):
        open(log, 'a').write(f'FAIL {rc}: stopped by run_all.py\n')
    fails = [ln for ln in txt.splitlines() if ln.startswith('FAIL')]
    line = (f"{'PASS' if rc == 0 else 'FAIL'} {board:16} {suite:10} {m[-1][0] + '/' + m[-1][1] if m else '-':7} "
            f"{(time.time() - t0) / 60:4.1f} min rc={rc}" + (f"  first: {fails[0][:120]}" if fails else ''))
    with open(os.path.join(work, 'summary.txt'), 'a') as f:
        f.write(line + '\n')
    print(line, flush=True)
    return rc == 0


def run_jobs(work, todo, jobs, share):
    """the longest first; of a group that shares a boot, one goes ahead and the others follow once it has booted"""
    todo = sorted(todo, key=lambda t: -MINUTES.get(t[2], 10))
    cv, ok, active, lead = threading.Condition(), [], [0], {}

    def booted(k):
        d, over = lead[k]
        return over[0] or os.path.exists(os.path.join(d, 'booted'))

    def one(t, over):
        good = False
        try:
            good = job(work, *t, share)
        finally:
            with cv:
                ok.append(good)
                active[0] -= 1
                over[0] = True
                cv.notify()
    with cv:
        while todo or active[0]:
            for t in list(todo):
                if active[0] >= jobs:
                    break
                k = (t[0], group(t[2])) if share and group(t[2]) else None
                if k in lead and not booted(k):
                    continue
                over = [False]
                if k and k not in lead:
                    lead[k] = (os.path.join(work, t[0], t[2].replace('/', '_').replace(',', '_')), over)
                    if os.path.exists(os.path.join(lead[k][0], 'booted')):
                        os.remove(os.path.join(lead[k][0], 'booted'))
                todo.remove(t)
                active[0] += 1
                threading.Thread(target=one, args=(t, over), daemon=True).start()
            cv.wait(2)
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('work')
    ap.add_argument('--jobs', type=int, default=max(2, min((os.cpu_count() or 4) // 2 + 2, (os.cpu_count() or 4) - 1)))
    ap.add_argument('--changed', help='source files, e.g. mod.c,lfoui.c: only their suites')
    ap.add_argument('--no-share', action='store_true')
    ap.add_argument('--list', action='store_true', help='print the suites, run nothing')
    ap.add_argument('--boards', default='playplus-1.3.0,play-1.6.0,play-1.6.0-k66')
    ap.add_argument('--only')
    ap.add_argument('--skip', default='')
    ap.add_argument('--images', default=os.path.join(CFW, 'build'))
    ap.add_argument('--resume', action='store_true')
    a = ap.parse_args()
    a.work = os.path.abspath(a.work)
    os.makedirs(a.work, exist_ok=True)
    todo, done, t0 = [], set(), time.time()
    only = set(a.only.split(',')) if a.only else None
    if a.changed:
        rel = related(a.changed.split(','))
        only = rel if only is None else only | rel if rel else None
    old = os.path.join(a.work, 'summary.txt')
    if a.resume and os.path.exists(old):
        done = {tuple(ln.split()[1:3]) for ln in open(old) if ln.startswith('PASS')}
    for b in a.boards.split(','):
        out = json.load(open(os.path.join(CFW, 'targets', b, 'target.json')))['output']
        ppf = [os.path.join(os.path.abspath(a.images), b, out)]
        if not os.path.exists(ppf[0]):
            print('no image for', b)
            continue
        for s in COMMON + (PLAYPLUS if b.startswith('playplus') else PLAY_RT if b == 'play-1.6.0' else PLAY_K66 if b == 'play-1.6.0-k66' else []):
            if s == 'menutree' and not os.path.exists(tree(b)):  # (made from the stock file: not in the public repository)
                print(f'menutree skipped on {b}: no {os.path.relpath(tree(b), CFW)} (vdev_menutree.py walk, on the stock file)')
                continue
            if (only is None or s in only) and s not in a.skip.split(','):
                todo += [(b, os.path.abspath(ppf[0]), p) for p in ([f'{s}/{x}' for x in SPLIT[s]] if s in SPLIT else [s]) if (b, p) not in done]
    if a.list:
        print(len(todo), 'jobs:', ' '.join(t[2] for t in todo))
        return
    ok = run_jobs(a.work, todo, a.jobs, not a.no_share)
    print(f'{sum(ok)}/{len(ok)} suites passed in {(time.time() - t0) / 60:.0f} min ({a.jobs} at once)')
    sys.exit(0 if all(ok) else 1)


if __name__ == '__main__':
    main()
