"""rasm's own DWARF: valid, and gdb sees .rasm lines, variables and frames."""

import os
import shutil
import subprocess

import pytest

from conftest import ROOT, assemble_and_link, build_text, needs_toolchain
from rasmc.dwarf import sleb, uleb

REPO = os.path.dirname(ROOT)
HAVE_GDB = shutil.which("gdb") is not None
DWARFDUMP = shutil.which("llvm-dwarfdump")
SAMPLE = os.path.join(REPO, "inputs", "day02_sample.txt")


def test_leb128():
    assert uleb(0) == [0] and uleb(127) == [127] and uleb(128) == [0x80, 1]
    assert uleb(624485) == [0xe5, 0x8e, 0x26]
    assert sleb(-8) == [0x78] and sleb(63) == [63] and sleb(64) == [0xc0, 0]
    assert sleb(-123456) == [0xc0, 0xbb, 0x78]


def test_no_dwarf_without_procs():
    src = "section .text\nglobal f\nf:  ret\n"
    asm, _, _ = build_text(src, dwarf=True)
    assert ".debug_info" not in asm


def build_day02(tmp_path):
    src = open(os.path.join(ROOT, "examples", "day02.rasm")).read()
    asm, _, _ = build_text(src, "day02.rasm", line=True, dwarf=True)
    path = tmp_path / "day02.asm"
    path.write_text(asm)
    exe = assemble_and_link(str(path), str(tmp_path / "day02"))
    line = next(i for i, l in enumerate(src.split("\n"), 1) if "add  total, dist" in l)
    return exe, line


@needs_toolchain
@pytest.mark.skipif(not DWARFDUMP, reason="llvm-dwarfdump not installed")
@pytest.mark.parametrize("day", ["01", "02", "03", "04"])
def test_dwarf_verifies(day, tmp_path):
    src = open(os.path.join(ROOT, "examples", f"day{day}.rasm")).read()
    asm, _, _ = build_text(src, f"day{day}.rasm", dwarf=True)
    path = tmp_path / f"day{day}.asm"
    path.write_text(asm)
    exe = assemble_and_link(str(path), str(tmp_path / f"day{day}"))
    r = subprocess.run([DWARFDUMP, "--verify", exe], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-3000:]


def gdb(exe, *cmds, mi=False):
    args = ["gdb", "-q", "-nx", "-batch"]
    for c in cmds:
        args += ["-ex", c]
    return subprocess.run(args + [exe], capture_output=True, text=True, timeout=60,
                          cwd=os.path.dirname(exe)).stdout


@needs_toolchain
@pytest.mark.skipif(not HAVE_GDB or not os.path.exists(SAMPLE), reason="needs gdb and sample")
def test_gdb_locals_and_backtrace(tmp_path):
    exe, line = build_day02(tmp_path)
    out = gdb(exe, f"break day02.rasm:{line}", f"run {SAMPLE}", "continue", "info locals",
              "print total + dist", "break get_index", "continue", "bt", "up", "info locals")
    first = out[out.index("info locals") if "info locals" in out else 0:]
    assert "total = 6" in out and "nxt = 121 'y'" in out and "dist = 2" in out
    assert "fp = <optimized out>" in out          # dead here: no location
    assert "= 8" in out                           # print total + dist
    assert "#0  get_index (c=121 'y') at day02.rasm:" in out
    assert "#1  0x" in out and "in main (argv=<optimized out>) at day02.rasm:" in out
    assert "total = 8" in first                   # caller frame, unwound through CFI


@needs_toolchain
@pytest.mark.skipif(not HAVE_GDB or not os.path.exists(SAMPLE), reason="needs gdb and sample")
def test_mi_lists_variables_without_frame_filters(tmp_path):
    """What CLion's Variables pane asks for."""
    exe, line = build_day02(tmp_path)
    cmds = "\n".join([f"-break-insert day02.rasm:{line}", f"-exec-arguments {SAMPLE}",
                      "-exec-run", "-exec-continue", "-stack-list-variables --simple-values",
                      "-gdb-exit"]) + "\n"
    out = subprocess.run(["gdb", "-q", "-nx", "-i=mi", exe], input=cmds, capture_output=True,
                         text=True, timeout=60).stdout
    assert '{name="total",type="long",value="6"}' in out
    assert '{name="nxt",type="unsigned char",value="121 \'y\'"}' in out


@needs_toolchain
@pytest.mark.skipif(not HAVE_GDB, reason="gdb not installed")
def test_unwinding_through_call_padding_and_stack_locals(tmp_path):
    src = """
extern C fill(ptr, i64)
extern C show(ptr)
section .text
export proc run(k) -> i64
    stack buf: 24
    var p: ptr, keep
    mov  keep, k
    call fill(buf, 3)
    lea  p, [buf]
    push rbx                    ; the next call needs alignment padding
    call show(p)
    pop  rbx
    return keep
endproc
"""
    c = r"""
#include <stdio.h>
void fill(long *p, long n) { for (long i = 0; i < n; i++) p[i] = 10 * (i + 1); }
void show(long *p) { printf("%ld\n", p[0]); }
long run(long);
int main(void) { return run(77) != 77; }
"""
    asm, _, _ = build_text(src, "st.rasm", line=True, dwarf=True)
    (tmp_path / "st.asm").write_text(asm)
    (tmp_path / "st.rasm").write_text(src)
    (tmp_path / "main.c").write_text(c)
    subprocess.run(["nasm", "-f", "elf64", str(tmp_path / "st.asm"), "-o", str(tmp_path / "st.o")],
                   check=True)
    exe = str(tmp_path / "st")
    subprocess.run(["gcc", "-g", "-O0", str(tmp_path / "main.c"), str(tmp_path / "st.o"), "-o", exe],
                   check=True)
    out = gdb(exe, "break show", "run", "bt", "up", "info locals", "print buf")
    assert "in run (k=<optimized out>) at st.rasm:12" in out
    assert "in main () at" in out                 # unwound past the padded call
    assert "keep = 77" in out
    assert "= {10, 20, 30}" in out
