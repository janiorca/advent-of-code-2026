"""Errors and warnings, plus exact output for the spec's small examples."""

import pytest

from conftest import build_text
from rasmc.diag import RasmError

PROC = "section .text\nproc g(a, b)\n    var q\n    stack buf: 16\n{}\nendproc\n"


def error_of(src):
    with pytest.raises(RasmError) as e:
        build_text(src)
    return e.value.diag.msg


def warnings_of(src):
    _, rep, _ = build_text(src)
    return [d.msg for d in rep.warnings()]


@pytest.mark.parametrize("body,msg", [
    ("    jmp .nowhere", "jump target '.nowhere' is not a label"),
    ("    jmp rax", "indirect jumps are not supported"),
    ("    mov rax, buf", "stack local 'buf' must be used inside [ ]"),
    ("    push rbx", "stack is not balanced at return"),
    ("    leave", "'leave' is not supported inside a proc"),
    ("foo:\n    nop", "non-local label 'foo' inside proc"),
    ("    mov rsp, rbp", "rsp is modified in a way rasm cannot track"),
    ("    db 1", "data definitions are not allowed inside a proc"),
    ("    section .data", "'section' is not allowed inside a proc"),
    ("    mov q, a+1", "used inside an expression"),
    ("    return 1", "returns void"),
    ("    var ch", "clashes with a register"),
    ("    var a", "already declared"),
    ("    jz .x\n    push rax\n.x:\n    pop rax", "stack depth differs where paths join"),
])
def test_errors(body, msg):
    assert msg in error_of(PROC.format(body))


def test_module_level_errors():
    assert "missing 'endproc'" in error_of("section .text\nproc f()\n    nop\n")
    assert "already defined" in error_of("proc f()\nendproc\nproc f()\nendproc\n")
    assert "'endproc' without a matching 'proc'" in error_of("endproc\n")
    assert "only allowed inside a proc" in error_of("var x\n")
    assert "takes 1 argument(s), 2 given" in error_of(
        "extern C f(i64)\nsection .text\nproc g()\n    call f(1, 2)\nendproc\n")
    assert "reserved for a later version" in error_of("extern C f(f64)\n")
    assert "more than 6" in error_of("extern C f(i64,i64,i64,i64,i64,i64,i64)\n")
    assert "has no result" in error_of(
        "extern C f()\nsection .text\nproc g()\n    var x\n    call f() -> x\nendproc\n")


def test_out_of_registers_explains_itself():
    names = [f"v{i}" for i in range(8)]
    body = "\n".join(f"    mov {v}, {i}" for i, v in enumerate(names))
    body += "\n    call f()\n" + "\n".join(f"    add v0, {v}" for v in names[1:]) + "\n    return v0"
    src = "extern C f()\nsection .text\nproc g() -> i64\n    var " + ", ".join(names) + "\n" + body + "\nendproc\n"
    with pytest.raises(RasmError) as e:
        build_text(src)
    d = e.value.diag
    assert "runs out of registers" in d.msg
    assert any("live across calls" in n for n in d.notes)


def test_warnings():
    src = """default rel
extern C puts(ptr) -> i32
extern bar
section .data
msg: db "hi", 0
tbl: dq 1, 2
section .text
proc f(a, b) -> i64
    var x, y, z
    mov  rcx, 5
    call puts(msg)
    add  rcx, 1
    mov  y, [tbl + a*8]
    add  x, 1
    call bar(a, b) -> z
    add  z, x
    add  z, y
endproc
"""
    w = warnings_of(src)
    assert any("reads rcx, which the call to 'puts'" in m for m in w)
    assert any("cannot be RIP-relative" in m for m in w)
    assert any("'x' may be read before it is written" in m for m in w)
    assert any("extern 'bar' has no signature" in m for m in w)
    assert any("can reach 'endproc' without returning" in m for m in w)


def test_unknown_instruction_is_conservative():
    src = "extern C f()\nsection .text\nproc g() -> i64\n    var x\n    mov x, 1\n    vzeroupper\n    return x\nendproc\n"
    asm, rep, results = build_text(src)
    assert any("unknown instruction 'vzeroupper'" in d.msg for d in rep.warnings())
    assert results[0].colors["x"] in ("rbx", "r12", "r13", "r14", "r15", "rbp")


GOLDEN_72 = """distance_to_next:    ; rasm: distance_to_next | cur=rdi nxt=rsi p=rcx d=rax | saves - | frame 0
    lea  rcx, [search_space]
.find_start:
    cmp  dil, [rcx]
    je   .found
    inc  rcx
    jmp  .find_start
.found:
    xor  rax, rax
.step:
    inc  rax
    cmp  sil, [rcx + rax]
    jne  .step
    ret
"""


def test_golden_spec_7_2():
    src = """section .rodata
search_space: db "roygbvroygbv"
section .text
proc distance_to_next(cur: u8, nxt: u8) -> i64
    var p: ptr, d
    lea  p, [search_space]
.find_start:
    cmp  cur, [p]
    je   .found
    inc  p
    jmp  .find_start
.found:
    xor  d, d
.step:
    inc  d
    cmp  nxt, [p + d]
    jne  .step
    return d
endproc
"""
    asm, rep, _ = build_text(src)
    assert GOLDEN_72 in asm
    assert not rep.diags


def test_parallel_move_cycle_spec_7_3():
    src = """extern C memcmp_like(ptr, ptr, i64) -> i64
section .text
proc swap_args(a: ptr, b: ptr) -> i64
    var r
    call memcmp_like(b, a, 16) -> r
    return r
endproc
"""
    asm, _, _ = build_text(src)
    body = asm[asm.index("swap_args:"):]
    assert "xchg rdi, rsi" in body and "mov edx, 16" in body
    assert body.index("xchg") < body.index("call memcmp_like wrt ..plt")


def test_passthrough_is_lossless():
    src = "default rel\nsection .text\nglobal f\nf:  mov rax, 1   ; c\n    ret\n" \
          "section .note.GNU-stack noalloc noexec nowrite progbits\n"
    asm, _, _ = build_text(src)
    assert asm == src
