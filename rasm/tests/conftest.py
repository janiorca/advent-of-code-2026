import os
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from rasmc.compile import Options  # noqa: E402
from rasmc.diag import Reporter  # noqa: E402
from rasmc.emit import compile_module, render  # noqa: E402

HAVE_TOOLCHAIN = all(shutil.which(t) for t in ("nasm", "gcc"))
needs_toolchain = pytest.mark.skipif(not HAVE_TOOLCHAIN, reason="nasm/gcc not installed")


def build_text(text, file="t.rasm", line=False, dwarf=False, **kw):
    """Compile rasm source text; returns (asm_text, reporter, results).
    dwarf=False keeps the output to code only, for tests that inspect it."""
    kw["dwarf"] = dwarf
    rep = Reporter(file)
    lines, results = compile_module(text, file, Options(line_directives=line, **kw), rep)
    return render(lines, file, line), rep, results


def assemble_and_link(asm_path, exe_path, extra=(), nasm_debug=False):
    """nasm_debug: use NASM's own DWARF (for --no-dwarf output with %line)."""
    obj = asm_path[:-4] + ".o"
    flags = ["-g", "-F", "dwarf"] if nasm_debug else []
    subprocess.run(["nasm", "-f", "elf64", *flags, asm_path, "-o", obj],
                   check=True, capture_output=True, text=True)
    subprocess.run(["gcc", "-g", obj, *extra, "-o", exe_path], check=True,
                   capture_output=True, text=True)
    return exe_path


C_PRELUDE = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
/* use at the top of a C function called from rasm code: aborts unless the
   call site had rsp 16-byte aligned (needs -fno-omit-frame-pointer) */
#define CHECK_ALIGN() do { if (((uintptr_t)__builtin_frame_address(0)) & 15) { \
    fprintf(stderr, "misaligned stack\n"); abort(); } } while (0)
"""


def run_program(rasm_src, c_src, tmp_path, name="prog"):
    """Compile rasm_src and c_src (which gets C_PRELUDE), link, run; returns stdout."""
    asm, rep, results = build_text(rasm_src, f"{name}.rasm", dwarf=True)
    asm_path = str(tmp_path / f"{name}.asm")
    with open(asm_path, "w") as f:
        f.write(asm)
    c_path = str(tmp_path / f"{name}_main.c")
    with open(c_path, "w") as f:
        f.write(C_PRELUDE + c_src)
    obj = asm_path[:-4] + ".o"
    exe = str(tmp_path / name)
    subprocess.run(["nasm", "-f", "elf64", asm_path, "-o", obj], check=True)
    subprocess.run(["gcc", "-O0", "-fno-omit-frame-pointer", "-fwrapv", c_path, obj, "-o", exe],
                   check=True)
    r = subprocess.run([exe], capture_output=True, text=True)
    assert r.returncode == 0, f"exit {r.returncode}: {r.stderr}\n{asm}"
    return r.stdout, asm, results
