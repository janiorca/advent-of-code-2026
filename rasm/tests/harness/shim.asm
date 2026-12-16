; long check_call(long (*fn)(long, long, long), long a, long b, long c)
; Calls fn(a, b, c) with canaries in every callee-saved register and aborts
; if any of them, or rsp, has changed when fn returns.
default rel
extern abort
global check_call

section .bss
saved_rsp:  resq 1

section .text
check_call:
    push rbx
    push rbp
    push r12
    push r13
    push r14
    push r15
    sub  rsp, 8                 ; 8 + 6*8 + 8 = 64: aligned at the call
    mov  rax, rdi
    mov  rdi, rsi
    mov  rsi, rdx
    mov  rdx, rcx
    mov  rbx, 0x1111111111111111
    mov  rbp, 0x2222222222222222
    mov  r12, 0x3333333333333333
    mov  r13, 0x4444444444444444
    mov  r14, 0x5555555555555555
    mov  r15, 0x6666666666666666
    mov  [saved_rsp], rsp
    call rax
    cmp  rsp, [saved_rsp]
    jne  .bad
    mov  r11, 0x1111111111111111
    cmp  rbx, r11
    jne  .bad
    mov  r11, 0x2222222222222222
    cmp  rbp, r11
    jne  .bad
    mov  r11, 0x3333333333333333
    cmp  r12, r11
    jne  .bad
    mov  r11, 0x4444444444444444
    cmp  r13, r11
    jne  .bad
    mov  r11, 0x5555555555555555
    cmp  r14, r11
    jne  .bad
    mov  r11, 0x6666666666666666
    cmp  r15, r11
    jne  .bad
    add  rsp, 8
    pop  r15
    pop  r14
    pop  r13
    pop  r12
    pop  rbp
    pop  rbx
    ret
.bad:
    call abort wrt ..plt

section .note.GNU-stack noalloc noexec nowrite progbits
