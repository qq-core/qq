#!/usr/bin/env python3
"""Check the Linux ELF heap during callbacks on C-created threads."""

import argparse
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from direct_host import direct_runner, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ('x86_64-linux', 'aarch64-linux')
SONAME = 'libqq_callback_threads.so'
SOURCE = r'''
import std/vec

extern callback_threads(f fn(uint) uint) uint uses mem sync
extern check_words(words const *uint,count,seed uint) uint uses mem

fill(seed uint) uint uses alloc mem:
 use values=vec.with_cap<uint>(4)
 count=if seed%8==0: 8193 else: 33+seed%5
 for i..count: values.push(seed+i)
 check_words(values.ptr,values.len,seed)

main() int uses alloc io mem sync:
 if callback_threads(fill)!=48: return 1
 puts("foreign callbacks ok")
 0
'''
DSO = r'''
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>

struct task {
    uint64_t (*callback)(uint64_t);
    pthread_barrier_t *start;
    uint64_t seed, result;
};

static void *worker(void *arg) {
    struct task *job = arg;
    const int rc = pthread_barrier_wait(job->start);
    if (rc && rc != PTHREAD_BARRIER_SERIAL_THREAD) abort();
    for (uint64_t i = 0; i < 16; ++i) job->result += job->callback(job->seed + i);
    return NULL;
}

uint64_t callback_threads(uint64_t (*callback)(uint64_t)) {
    pthread_barrier_t start;
    struct task jobs[] = {{callback, &start, 0, 0}, {callback, &start, 32, 0}, {callback, &start, 64, 0}};
    pthread_t threads[2];
    if (pthread_barrier_init(&start, NULL, 3)) abort();
    for (int i = 0; i < 2; ++i) if (pthread_create(&threads[i], NULL, worker, &jobs[i])) abort();
    worker(&jobs[2]);
    for (int i = 0; i < 2; ++i) if (pthread_join(threads[i], NULL)) abort();
    if (pthread_barrier_destroy(&start)) abort();
    return jobs[0].result + jobs[1].result + jobs[2].result;
}

uint64_t check_words(const uint64_t *words, uint64_t count, uint64_t seed) {
    for (uint64_t i = 0; i < count; ++i) if (words[i] != seed + i) return 0;
    return 1;
}
'''


def tools_for(target, sysroot):
    runner = direct_runner(target, ROOT)
    if runner == ():
        cc, dump = shutil.which('cc'), shutil.which('objdump')
    elif runner and target == 'aarch64-linux' and (sysroot / 'lib/ld-linux-aarch64.so.1').is_file():
        runner = (*runner, '-L', str(sysroot))
        cc, dump = shutil.which('aarch64-linux-gnu-gcc'), shutil.which('aarch64-linux-gnu-objdump')
    else:
        return None
    if cc and dump:
        return runner, cc, dump
    return None


def run(args, work, settings=None):
    return subprocess.run(args, cwd=work, env=settings, check=True, capture_output=True, timeout=45).stdout


def exercise(qq, target, tools, work):
    runner, cc, dump = tools
    work.mkdir()
    empty = work / 'empty'
    empty.mkdir()
    (work / 'main.qq').write_text(SOURCE, encoding='utf-8')
    (work / 'callbacks.c').write_text(DSO, encoding='utf-8')
    run([cc, '-O2', '-shared', '-fPIC', '-pthread', '-Wall', '-Wextra', '-Werror',
         f'-Wl,-soname,{SONAME}', '-o', SONAME, 'callbacks.c'], work)
    settings = {'PATH': str(empty), 'QQ_STD': str(ROOT / 'std'), 'QQ_NO_CACHE': '1', 'LC_ALL': 'C'}
    for mode, opts in (('checked', ()), ('release', ('--release',))):
        binary = work / mode
        receipt = work / f'{mode}.json'
        run([qq, 'build', '-t', target, '--verify-output', '--receipt', receipt,
             '-l', SONAME, *opts, '-o', binary, 'main.qq'], work, settings)
        verified_artifact(receipt.read_bytes(), binary, target, mode == 'release')
        code = run([dump, '-d', '-j', '.text', binary], work).decode()
        # Check emission before running any concurrent callbacks on the compiler under test.
        locks = (r'\block\s+cmpxchg',) if target == 'x86_64-linux' else (r'\bldaxr\b', r'\bstlxr\b')
        if not all(re.search(pattern, code) for pattern in locks):
            raise ValueError(f'{target} {mode} hosted allocator is missing its bin locks')
        command = [*runner, '-E', f'LD_LIBRARY_PATH={work}'] if runner else []
        execution = settings if runner else dict(settings, LD_LIBRARY_PATH=str(work))
        actual = run([*command, binary], work, execution)
        if actual != b'foreign callbacks ok\n':
            raise ValueError(f'{target} {mode} wrong callback output {actual!r}')
        print(f'PASS {target} {mode} hosted heap locks and foreign callbacks', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--target', choices=TARGETS, action='append')
    parser.add_argument('--aarch64-sysroot', type=Path, default=Path('/usr/aarch64-linux-gnu'))
    args = parser.parse_args()
    if sys.platform != 'linux':
        print('SKIP hosted Linux required')
        return
    with tempfile.TemporaryDirectory(prefix='qq-foreign-threads-') as directory:
        for target in dict.fromkeys(args.target or TARGETS):
            tools = tools_for(target, args.aarch64_sysroot.resolve())
            if tools is None:
                print(f'SKIP {target} needs a glibc runner, C compiler and disassembler')
                continue
            exercise(args.qq.resolve(), target, tools, Path(directory).resolve() / target)


if __name__ == '__main__':
    main()
