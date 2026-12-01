default rel
extern fopen, fgets, strtol, printf, fclose
global main

section .rodata
mode:   db "r", 0
fmt:    db "%ld", 10, 0

section .bss
in_line:    resb 256        ;data to receive the line from fgets
instances:  resq 1024       ;reserve an array 1024 qwords (64bits each). Everything in .bss gets initialized to 0
highest:    resq 1

section .text

top_three:
; Loop through all the numberr instances, keeping track of the 3 numbers that were most frequently present
; returns the values of the top 3 multiplied in rax
    xor r8, r8
    xor r9, r9
    xor r10, r10            ; reset the counters for largest. Keep track of the actaul values n r11, r12 and r13 (no need to reset)
    mov  r15, [highest]
    inc  r15
    lea  rdi, [instances]   ; start reading the instances
.max_tracker:
    dec  r15
    mov  rax, [rdi+r15*8]

.first:
    cmp  rax, r8
    jl  .second
    mov  r10, r9            ; udate the counts
    mov  r9, r8
    mov  r8, rax
    mov  r13, r12            ; udate the values
    mov  r12, r11
    mov  r11, r15
    jmp .tracker_loop
.second:
    cmp  rax, r9
    jl  .third
    mov  r10, r9            ; udate the counts
    mov  r9, rax
    mov  r13, r12            ; udate the values
    mov  r12, r15
    jmp .tracker_loop
.third:
    cmp  rax, r10
    jl  .tracker_loop
    mov  r10, rax            ; udate the counts
    mov  r13, r15            ; udate the values

 .tracker_loop:
    test r15, r15           ; do we still have number left
    jnz .max_tracker

    imul r11, r12           ; mutiply the top 3 values
    imul r11, r13
    mov  rax, r11
    ret

bottom_three:
; Loop through all the numberr instances, keeping track of the 3 numbers that were most infrequently present
; returns the values of the top 3 multiplied in rax
    mov  r15, [highest]
    mov  r8, r15
    mov  r9, r15
    mov  r10, r15            ; reset the counters for smallest. Keep track of the actaul values n r11, r12 and r13 (no need to reset)
    inc  r15
    lea  rdi, [instances]   ; start reading the instances
.max_tracker:
    dec  r15
    mov  rax, [rdi+r15*8]
    cmp  rax, 0             ; skip zero counts. They are not present at all
    je   .tracker_loop

.first:
    cmp  rax, r8
    jg  .second
    mov  r10, r9            ; udate the counts
    mov  r9, r8
    mov  r8, rax
    mov  r13, r12            ; udate the values
    mov  r12, r11
    mov  r11, r15
    jmp .tracker_loop
.second:
    cmp  rax, r9
    jg  .third
    mov  r10, r9            ; udate the counts
    mov  r9, rax
    mov  r13, r12            ; udate the values
    mov  r12, r15
    jmp .tracker_loop
.third:
    cmp  rax, r10
    jg  .tracker_loop
    mov  r10, rax            ; udate the counts
    mov  r13, r15            ; udate the values

 .tracker_loop:
    test r15, r15           ; do we still have number left
    jnz .max_tracker

    imul r11, r12           ; mutiply the top 3 values
    imul r11, r13
    mov  rax, r11
    ret


main:
    push rbx              ; ABI standard -- callee saved rbx rbp r12–r15 (and rsp)
    push r12              ; ABI standard -- caller saved rax rcx rdx rsi rdi r8–r11
    push r13              ; 3 pushes + return address keeps rsp 16-byte aligned
    push r14              ; 3 pushes + return address keeps rsp 16-byte aligned
    push r15              ; 3 pushes + return address keeps rsp 16-byte aligned
    mov  rdi, [rsi+8]     ; argv[1]     ; rdi = pointer to the file path
    lea  rsi, [mode]                    ; rsi = fopen mode
    call fopen wrt ..plt    ; calls fopen      with..respect..to..position..linkage..table   (we build a PIE. Position Independent Executable)
    mov  rbx, rax         ; store FILE* (callee-saved, survives calls)
    xor  r15, r15         ; keep track of max value
.next:
    lea  rdi, [in_line]     ; rdi = &in_line
    mov  esi, 256          ; esi = max chars to read
    mov  rdx, rbx          ; FP into rdx (kept RBX)
    call fgets wrt ..plt   ; number of chars read => rax
    test rax, rax          ; 0 => we finished reading all the lines
    jz   .lines_read
    lea  rdi, [in_line]    ; rdi = &in_line
    xor  esi, esi          ; esi =  NULL, dont care about where we ended up
    mov  edx, 10           ; base 10
    call strtol wrt ..plt

    cmp  rax, r15               ; keep track of number of highest value read
    cmovg r15, rax              ; update r15 if rax was greater

    lea  rdi, [instances]   ; update the counter for the number (each number has a counter based on its location)
    inc qword [rdi+rax*8]
    jmp  .next
.lines_read:
    mov  rdi, rbx           ; done with the file handle,
    call fclose wrt ..plt   ; close it
    mov  [highest], r15     ; store highest value found

    call top_three
    lea  rdi, [fmt]
    mov  rsi, rax
    xor  eax, eax         ; varargs: no vector registers used
    call printf wrt ..plt

    call bottom_three
    lea  rdi, [fmt]
    mov  rsi, rax
    xor  eax, eax         ; varargs: no vector registers used
    call printf wrt ..plt

    xor  eax, eax         ; return 0
    pop  r15              ; ABI call standard
    pop  r14              ; ABI call standard
    pop  r13              ; ABI call standard
    pop  r12
    pop  rbx
    ret

section .note.GNU-stack noalloc noexec nowrite progbits   ; silences a linker warning
