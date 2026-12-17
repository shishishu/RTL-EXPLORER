#!/usr/bin/env python3
"""Retry ABC failures with cleanup or timeouts with a longer wall-clock limit."""
import argparse
import json
import sys
sys.dont_write_bytecode = True
import calibrate as cal

# Equivalent to the built-in fast + constr + 100 ps ABC script except for cleanup.
# map can leave nodes without fanout, which cause ABC's buffer command to abort.
CLEAN = ('-script +strash;dretime;retime,-o,-D,100;map,-D,100;cleanup;buffer;'
         'upsize,-D,100;dnsize,-D,100;stime,-p -constr abc.constr')


def retry_name(item):
    if item.get('error','').startswith(('gate simulation timeout', 'map timeout')):
        return item['method']+'-extended'
    if (item['method'] in ('fast','full-fast')
            and item.get('error','').startswith('map error')):
        return item['method']+'-clean'
    return None


def retry_config(config, retry):
    return config + (CLEAN.encode() if retry.endswith('-clean') else b'extended-limit-600')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--clean-only', action='store_true',
                        help='Only clean up failed fast ABC maps, leaving long timeouts for later.')
    parser.add_argument('--strategy', choices=cal.STRATEGIES)
    args = parser.parse_args()
    failures = []
    for group in ('pairs','llm'):
        config = cal.ROOT/f'{group}-config.json'
        if not config.exists():
            continue
        data = cal.load(config)
        if data['versions'] != cal.run.provenance():
            raise ValueError('Retry requires the same tools and upstream')
        config = json.dumps(data,sort_keys=True).encode()
        for method in data['strategies']:
            if args.strategy and args.strategy != method:
                continue
            for file in sorted((cal.ROOT/group/method).glob('*.json')):
                original = cal.load(file)
                retry = retry_name(original)
                if not retry or (args.clean_only and not retry.endswith('-clean')):
                    continue
                key = retry_config(config, retry)
                name = original['name']
                if retry.endswith('-extended'):
                    cal.STRATEGIES[retry] = cal.STRATEGIES[method]
                else:
                    cal.STRATEGIES[retry] = (cal.STRATEGIES[method][0], CLEAN)
                cal.worker((original['case'],name,retry,original['strict'],group,True,key))
                if 'error' in cal.load(cal.ROOT/group/retry/file.name):
                    failures.append(name)
    if failures:
        sys.exit(f'Failed retries: {failures}')


if __name__ == '__main__':
    # Apply a larger wall-clock budget only in this serial retry process.
    command = cal.run.command
    def extended(folder, label, args, timeout, env=None):
        if label == 'map' or args[0] == 'vvp':
            timeout = 600
        return command(folder, label, args, timeout, env)
    cal.run.command = extended
    main()
