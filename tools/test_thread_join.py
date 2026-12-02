"""Run production Thread startup, erase and dataset entry points with a fake radio."""
import argparse
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cc', default='cc')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source = (root / 'main/thread.c').read_text(encoding='utf-8')
    startup = source[source.index('static otInstance *initialized_instance('):
                     source.index('/* Boot-time BR outcome')]
    join = source[source.index('esp_err_t thread_forget('):
                  source.index('esp_err_t thread_form_network(')]
    hex_entry = source[source.index('static int hex_nibble('):
                       source.index('esp_err_t thread_set_enabled(')]
    compiler = [args.cc] + (['cc'] if Path(args.cc).stem == 'zig' else [])
    with tempfile.TemporaryDirectory(prefix='thread-join-tests-') as directory:
        directory = Path(directory)
        (directory / 'thread_join_production.inc').write_text(startup + join + hex_entry, encoding='utf-8')
        exe = directory / 'thread-join.exe'
        for defines in ([], ['-DCORES3_OPENTHREAD_TRACKED_INSTANCE=1']):
            subprocess.run(compiler + defines + ['-std=c11', '-Wall', '-Wextra', '-Werror',
                           '-I', str(directory), str(root / 'tools/tests/thread_join_harness.c'),
                           '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True, timeout=10)


if __name__ == '__main__':
    main()
