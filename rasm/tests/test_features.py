"""Language features, checked by running small programs against C."""

import re

from conftest import build_text, needs_toolchain, run_program

pytestmark = needs_toolchain


def test_result_and_argument_widening(tmp_path):
    src = """
extern C neg5() -> i32
extern C ub200() -> u8
extern C sb() -> i8
extern C take32(i32) -> i64
extern C take64(i64) -> i64
section .text
export proc run() -> i64
    var a, b, c, d: i32, e, total
    call neg5() -> a            ; i32 -> i64: sign-extended
    call ub200() -> b           ; u8 -> i64: zero-extended
    call sb() -> c              ; i8 -> i64: sign-extended
    mov  d, -3
    call take64(d) -> e         ; i32 var -> i64 param: sign-extended
    mov  total, a
    add  total, b
    add  total, c
    add  total, e
    mov  e, 0x100000007
    call take32(e) -> e         ; only the low 32 bits are passed
    imul total, e
    return total
endproc
"""
    c = r"""
int neg5(void) { CHECK_ALIGN(); return -5; }
unsigned char ub200(void) { return 200; }
signed char sb(void) { return -2; }
long take32(int x) { return x; }
long take64(long x) { return x; }
long run(void);
int main(void) { printf("%ld\n", run()); return 0; }
"""
    out, _, _ = run_program(src, c, tmp_path)
    assert int(out) == (-5 + 200 - 2 - 3) * 7


def test_preserves_all_lets_caller_keep_values_in_scratch_registers(tmp_path):
    src = """
extern C report(i64, i64, i64)
section .text
proc dirty(x) -> i64 preserves all
    var t
    mov  rcx, 1                 ; dirties registers the caller may be using
    mov  r8, 2
    mov  r11, 3
    lea  t, [x + 1]
    return t
endproc

export proc run(a, b, c)
    var s
    call dirty(a) -> s
    call dirty(s) -> s
    call report(a, b, s)
    call report(c, b, a)
endproc
"""
    c = r"""
void report(long x, long y, long z) { CHECK_ALIGN(); printf("%ld %ld %ld\n", x, y, z); }
void run(long, long, long);
int main(void) { run(10, 20, 30); return 0; }
"""
    out, asm, results = run_program(src, c, tmp_path)
    assert out == "10 20 12\n30 20 10\n"
    dirty = next(r for r in results if r.name == "dirty")
    assert set(dirty.saves) == {"rcx", "r8", "r11"}


def test_pinned_parameters(tmp_path):
    src = """
section .text
proc fill(dst: ptr @ rdi, n @ rcx, val: u8 @ rax)
    rep  stosb
endproc

export proc run(buf: ptr) -> i64
    call fill(buf, 5, 'x')
    mov  byte [buf + 5], 0
    return 5
endproc
"""
    c = r"""
long run(char *);
int main(void) { char b[16]; run(b); printf("%s\n", b); return 0; }
"""
    out, asm, results = run_program(src, c, tmp_path)
    assert out == "xxxxx\n"
    fill = next(r for r in results if r.name == "fill")
    assert fill.colors == {}     # params never move: no variables needed


def test_stack_locals_and_alignment_padding(tmp_path):
    src = """
extern C fill(ptr, i64)
extern C show(ptr)
section .text
export proc run()
    stack buf: 24
    stack v: 16 align 16
    var p: ptr
    call fill(buf, 3)
    lea  p, [v]
    mov  qword [p], 7
    push rbx                    ; makes the next call misaligned: rasm pads it
    call show(buf)
    pop  rbx
    call show(&[buf+8])
endproc
"""
    c = r"""
void fill(long *p, long n) { CHECK_ALIGN(); for (long i = 0; i < n; i++) p[i] = 10 * (i + 1); }
void show(long *p) { CHECK_ALIGN(); printf("%ld\n", p[0]); }
void run(void);
int main(void) { run(); return 0; }
"""
    out, asm, results = run_program(src, c, tmp_path)
    assert out == "10\n20\n"
    assert re.search(r"sub rsp, 8\n(\.\.@rasm_\d+:\n)?    call show", asm)


def test_raw_call_outside_proc_and_early_return(tmp_path):
    src = """
default rel
extern C printf(ptr, ...) -> i32
section .rodata
fmt: db "%ld %ld", 10, 0
section .text
global raw
raw:                            ; plain NASM function using call(...) syntax
    push rbx
    mov  rbx, rdi
    call printf(fmt, rbx, 42)
    pop  rbx
    ret

export proc clamp(x) -> i64
    cmp  x, 100
    jle  .small
    return 100
.small:
    return x
endproc
"""
    c = r"""
void raw(long);
long clamp(long);
int main(void) { raw(7); printf("%ld %ld\n", clamp(5), clamp(500)); return 0; }
"""
    out, asm, results = run_program(src, c, tmp_path)
    assert out == "7 42\n5 100\n"
    clamp = next(r for r in results if r.name == "clamp")
    assert clamp.saves == []
    assert "jmp .rasm_exit" not in asm      # empty epilogue: returns become ret


def test_noreturn_ends_liveness(tmp_path):
    src = """
extern C exit(i32) -> noreturn
extern C puts(ptr) -> i32
section .rodata
msg: db "bye", 0
section .text
export proc run(code: i32)
    var keep
    mov  keep, code
    call puts(msg)
    call exit(keep)
endproc
"""
    asm, rep, results = build_text(src, gdb_script=False)
    run = results[0]
    assert run.colors["keep"] in ("rbx", "r12", "r13", "r14", "r15", "rbp")
    assert not rep.warnings()
    assert asm.rstrip().split("\n")[-3].strip() == "call exit wrt ..plt"


def test_views_and_line_directives():
    src = "section .text\nproc f(x) -> i32\n    var y\n    mov y.d, x.d\n    add y.d, 1\n    return y.d\nendproc\n"
    asm, _, _ = build_text(src, "v.rasm", line=True)
    assert re.search(r"%line \d+\+\d v\.rasm", asm)
    plain, _, _ = build_text(src, "v.rasm")
    assert "mov eax, edi" in plain or "mov edi, edi" not in plain
