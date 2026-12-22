"""Ported Advent of Code days: build, run on the sample inputs, compare with the
known answers (and with the hand-written binaries when they are built)."""

import os
import subprocess

import pytest

from conftest import ROOT, assemble_and_link, build_text, needs_toolchain
from rasmc.diag import Reporter
from rasmc.lint import lint_file

REPO = os.path.dirname(ROOT)
EXPECTED = {
    "01": "186276\n193050\n",
    "02": "16\n32\n",
    "03": "2\n",
    "04": "31\n16\n",
}


def example(day):
    with open(os.path.join(ROOT, "examples", f"day{day}.rasm")) as f:
        return f.read()


@needs_toolchain
@pytest.mark.parametrize("dwarf", [True, False], ids=["rasm-dwarf", "nasm-g"])
@pytest.mark.parametrize("day", sorted(EXPECTED))
def test_example_runs(day, dwarf, tmp_path):
    asm, rep, _ = build_text(example(day), f"day{day}.rasm", line=True, dwarf=dwarf)
    assert not rep.warnings(), [d.format() for d in rep.warnings()]
    path = str(tmp_path / f"day{day}.asm")
    with open(path, "w") as f:
        f.write(asm)
    exe = assemble_and_link(path, str(tmp_path / f"day{day}"), nasm_debug=not dwarf)
    sample = os.path.join(REPO, "inputs", f"day{day}_sample.txt")
    if not os.path.exists(sample):
        pytest.skip("sample input not present")
    out = subprocess.run([exe, sample], capture_output=True, text=True, check=True).stdout
    assert out == EXPECTED[day]
    original = os.path.join(REPO, f"day{day}")
    if os.path.exists(original):
        ref = subprocess.run([original, sample], capture_output=True, text=True).stdout
        assert out == ref


@pytest.mark.parametrize("day", sorted(EXPECTED))
def test_example_output_is_lint_clean(day):
    asm, _, _ = build_text(example(day), f"day{day}.rasm")
    rep = Reporter("out.asm")
    lint_file(asm, "out.asm", rep)
    assert not rep.warnings(), [d.format() for d in rep.warnings()]


def test_day01_main_matches_spec():
    """The spec's worked example (section 7.1)."""
    asm, _, results = build_text(example("01"), "day01.rasm")
    main = next(r for r in results if r.name == "main")
    assert main.colors == {"argv": "rsi", "fp": "rbx", "max": "r12", "n": "rax", "base": "rcx"}
    assert main.saves == ["rbx", "r12"]
    assert main.frame == 8
    body = asm[asm.index("main:"):]
    assert "    mov rdi, [rsi+8]\n    lea rsi, [mode]\n    call fopen wrt ..plt" in body


def test_leaf_procs_need_no_saves():
    _, _, results = build_text(example("01"), "day01.rasm")
    for r in results:
        if r.name in ("top_three", "bottom_three"):
            assert r.saves == [] and r.frame == 0
            assert r.colors["v1"] == "rax"       # returned value lands in rax
