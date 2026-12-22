"""Random programs: compile, link against a canary-checking harness, run, and
compare with a reference interpreter. Set RASM_FUZZ=N for more cases."""

import os
import random
import shutil
import subprocess

import pytest

from conftest import ROOT, build_text, needs_toolchain
from fuzzgen import Program, signed
from rasmc.diag import RasmError, Reporter
from rasmc.lint import lint_file

N = int(os.environ.get("RASM_FUZZ", "80"))
DWARFDUMP = shutil.which("llvm-dwarfdump")
HARNESS = os.path.join(ROOT, "tests", "harness")


@pytest.fixture(scope="module")
def harness_objs(tmp_path_factory):
    d = tmp_path_factory.mktemp("harness")
    shim = str(d / "shim.o")
    drv = str(d / "harness.o")
    subprocess.run(["nasm", "-f", "elf64", os.path.join(HARNESS, "shim.asm"), "-o", shim], check=True)
    subprocess.run(["gcc", "-c", "-O0", "-fno-omit-frame-pointer", "-fwrapv",
                    os.path.join(HARNESS, "harness.c"), "-o", drv], check=True)
    return [shim, drv]


@needs_toolchain
def test_fuzz(tmp_path, harness_objs):
    rng = random.Random(99)
    ran = skipped = 0
    for seed in range(N):
        prog = Program(seed)
        src = prog.render()
        try:
            asm, rep, _ = build_text(src, f"fuzz{seed}.rasm", dwarf=True)
        except RasmError as e:
            if "runs out of registers" in str(e):
                skipped += 1
                continue
            raise AssertionError(f"seed {seed}: {e}\n{src}")
        lrep = Reporter("out.asm")
        lint_file(asm, "out.asm", lrep)
        assert not lrep.warnings(), f"seed {seed}: lint on output:\n" + \
            "\n".join(d.format() for d in lrep.warnings()) + "\n" + asm
        asm_path = str(tmp_path / f"p{seed}.asm")
        obj = asm_path[:-4] + ".o"
        exe = str(tmp_path / f"p{seed}")
        with open(asm_path, "w") as f:
            f.write(asm)
        subprocess.run(["nasm", "-f", "elf64", asm_path, "-o", obj], check=True)
        subprocess.run(["gcc", obj, *harness_objs, "-o", exe], check=True)
        if DWARFDUMP and seed % 10 == 0:
            v = subprocess.run([DWARFDUMP, "--verify", exe], capture_output=True, text=True)
            assert v.returncode == 0, f"seed {seed}: invalid DWARF\n{v.stdout[-2000:]}"
        for _ in range(2):
            a, b, c = (rng.choice([0, 1, -1, 7, 1000, -12345, 1 << 33]) for _ in range(3))
            r = subprocess.run([exe, str(a), str(b), str(c)], capture_output=True, text=True)
            assert r.returncode == 0, f"seed {seed}: crashed ({r.returncode}) {r.stderr}\n{src}\n{asm}"
            want = prog.run(a, b, c)
            assert int(r.stdout) == want, f"seed {seed} args {a} {b} {c}: got {r.stdout} want {want}\n{src}\n{asm}"
        ran += 1
    assert ran >= N * 0.7, f"too many allocation failures: {skipped}/{N}"
    print(f"fuzz: {ran} programs run, {skipped} skipped (out of registers)")


def test_interpreter_sanity():
    p = Program(5)
    assert isinstance(p.run(1, 2, 3), int)
    assert signed((1 << 64) - 1) == -1
