"""Install the A2 V2.5.0 replay option in the bundled benchmark client."""
import argparse
import os
from pathlib import Path
import tempfile


def patch_benchmark(text):
    flag = "            q.add_argument('--prefill-pairing', choices=('v2.5.0',))"
    params = """        if a.command == 'replay' and a.prefill_pairing:
            if not a.force_light or a.tfs_policy != 'tfs':
                raise ValueError('Pairing comparison needs --force-light --tfs-policy tfs')
            replay_extra['kv_transfer_params']['prefill_pairing'] = True
            replay_extra['kv_transfer_params']['prefill_pairing_version'] = a.prefill_pairing
"""
    if flag in text and params in text:
        return text
    anchor = "            q.add_argument('--tfs-policy'"
    replay = "        replay_extra = {'kv_transfer_params': {'enable_phase2_dump': a.replay_phase2_dump == 'on'}}\n"
    if text.count(anchor) != 1 or text.count(replay) != 1 or '--prefill-pairing' in text:
        raise ValueError('Expected the benchmark.py supplied with this A2 release')
    return text.replace(anchor, flag + '\n' + anchor).replace(replay, replay + params)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    path = Path(__file__).resolve().with_name('benchmark.py')
    before = path.read_text(encoding='utf-8')
    after = patch_benchmark(before)
    compile(after, str(path), 'exec')
    if args.check or after == before:
        print('PREFLIGHT_OK' if args.check else 'ALREADY_INSTALLED')
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + '.', delete=False) as f:
        tmp = Path(f.name)
        f.write(after.encode('utf-8'))
    try:
        tmp.chmod(path.stat().st_mode & 0o7777)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    print('INSTALL_OK', path)


if __name__ == '__main__':
    main()
