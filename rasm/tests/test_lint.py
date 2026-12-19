"""Lint mode on plain NASM."""

import os

import pytest

from conftest import ROOT
from rasmc.diag import Reporter
from rasmc.lint import lint_file

REPO = os.path.dirname(ROOT)


def lint(text):
    rep = Reporter("t.asm")
    lint_file(text, "t.asm", rep)
    return [d.msg for d in rep.warnings()]


HEAD = "default rel\nextern printf, puts\nsection .data\nfmt: db '%d', 0\ntbl: dq 1, 2\nsection .text\n"


def test_unsaved_callee_saved():
    msgs = lint(HEAD + "f:\n    mov rbx, 1\n    ret\n")
    assert msgs == ["'f' writes callee-saved rbx without saving it"]


def test_saved_callee_saved_is_fine():
    assert lint(HEAD + "f:\n    push rbx\n    mov rbx, 1\n    pop rbx\n    ret\n") == []


def test_read_after_call():
    msgs = lint(HEAD + "f:\n    sub rsp, 8\n    mov rcx, 1\n    call puts wrt ..plt\n"
                "    add rax, rcx\n    add rsp, 8\n    ret\n")
    assert any("reads rcx" in m for m in msgs)


def test_local_callee_clobbers_are_precise():
    src = HEAD + ("g:\n    push r9\n    mov r9, 5\n    pop r9\n    ret\n"
                  "f:\n    mov r9, 1\n    call g\n    mov rax, r9\n    ret\n")
    assert lint(src) == []


def test_misaligned_call_and_varargs():
    msgs = lint(HEAD + "f:\n    lea rdi, [fmt]\n    call printf wrt ..plt\n    ret\n")
    assert any("misaligned" in m for m in msgs)
    assert any("variable arguments" in m for m in msgs)


def test_missing_plt_and_rip_index():
    msgs = lint(HEAD + "f:\n    sub rsp, 8\n    call puts\n    mov rax, [tbl + rcx*8]\n"
                "    add rsp, 8\n    ret\n")
    assert any("wrt ..plt" in m for m in msgs)
    assert any("RIP-relative" in m for m in msgs)


@pytest.mark.parametrize("day,expected", [
    ("01", {"'top_three' writes callee-saved r12 r13 r15 without saving it",
            "'bottom_three' writes callee-saved r12 r13 r15 without saving it"}),
    ("02", {"'get_index' writes callee-saved rbx without saving it",
            "'distance_to_next' writes callee-saved rbx without saving it"}),
    ("03", set()),
    ("04", set()),
])
def test_handwritten_days(day, expected):
    path = os.path.join(REPO, f"day{day}.asm")
    if not os.path.exists(path):
        pytest.skip("hand-written solution not present")
    assert set(lint(open(path).read())) == expected
