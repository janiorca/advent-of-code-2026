"""The embedded gdb script: variable/register map at each source line."""

import os
import shutil
import subprocess

import pytest

from conftest import ROOT, assemble_and_link, build_text, needs_toolchain

REPO = os.path.dirname(ROOT)


def test_debug_table_tracks_liveness():
    src = open(os.path.join(ROOT, "examples", "day02.rasm")).read()
    _, _, results = build_text(src, "day02.rasm")
    main = results[-1]
    line = next(i for i, l in enumerate(src.split("\n"), 1) if "add  total, dist" in l)
    names = [n for n, _, _ in main.debug[line]]
    assert names == ["pos", "total", "counts_p", "nxt", "dist"]
    assert dict((n, r) for n, r, _ in main.debug[line])["dist"] == "rax"
    assert "fp" not in names                       # dead by then: not shown
    header = main.debug[min(main.debug)]
    assert header == [("argv", "rsi", "ptr")]      # params still in arrival registers


def test_script_section_is_optional():
    src = "section .text\nproc f(x) -> i64\n    return x\nendproc\n"
    with_script, _, _ = build_text(src, gdb_script=True)
    without, _, _ = build_text(src)
    assert ".debug_gdb_scripts" in with_script
    assert ".debug_gdb_scripts" not in without


@needs_toolchain
@pytest.mark.skipif(not shutil.which("gdb"), reason="gdb not installed")
def test_gdb_shows_variables(tmp_path):
    src = open(os.path.join(ROOT, "examples", "day02.rasm")).read()
    sample = os.path.join(REPO, "inputs", "day02_sample.txt")
    if not os.path.exists(sample):
        pytest.skip("sample input not present")
    asm, _, _ = build_text(src, "day02.rasm", line=True, dwarf=True, gdb_script=True)
    with open(tmp_path / "day02.asm", "w") as f:
        f.write(asm)
    exe = assemble_and_link(str(tmp_path / "day02.asm"), str(tmp_path / "day02"))
    line = next(i for i, l in enumerate(src.split("\n"), 1) if "add  total, dist" in l)
    out = subprocess.run(
        ["gdb", "-q", "-batch", "-nx", "-iex", f"add-auto-load-safe-path {tmp_path}",
         "-ex", f"break day02.rasm:{line}", "-ex", f"run {sample}",
         "-ex", "continue", "-ex", "rasm-vars", "-ex", "print $v_total",
         "-ex", "print $v_fp", "-ex", "bt full 1", exe],
        capture_output=True, text=True, timeout=60).stdout
    assert "total        r12     i64   6" in out
    assert "nxt          r14     u8    121 'y'" in out
    assert "= 6\n" in out                 # $v_total
    assert "= void\n" in out              # $v_fp: not live here
    assert "        dist = 2" in out      # frame filter (bt full)
