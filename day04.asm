default rel
extern fopen, fgets, strtol, printf, fclose
global main

LINE_LEN equ 16
MAX_LINES equ 5000

section .rodata
mode:   db "r", 0
fmt:    db "%ld", 10, 0

section .bss
lines:         resb MAX_LINES*LINE_LEN     ;data to for all lines
trimmed_lines: resb MAX_LINES*LINE_LEN     ;data to for all lines
sequence:   resq 256                    ;the current sequence

section .text

trim_arrays:
; trim string pointed to by edi into string pointed to esi.
; skips 0s and line feeds
; rdx = input
; rsi = output
; rax = input len
    push rbx
    push r8
    push rcx

    xor rbx, rbx    ; dest pos
    xor r8, r8      ; source pos

.loop:
    mov  cl, [rdx+r8]       ; skip the unwatned chars
    cmp  cl, 0
    je   .skip
    cmp   cl, 10
    je   .skip
    mov  [rsi+rbx], cl      ; still here, not one one of the unwated chars, copy to dest
    inc  rbx
.skip:
    inc  r8
    cmp  r8, rax
    jne  .loop

    mov  [rsi+rbx], byte 0  ; null ternninate

    pop  rcx
    pop  r8
    pop  rbx
    ret

solve_line:
; solve_line. Works out the minimum number of commands required to present the string passed in r9
; in : r9
; out: rax
.line_loop:
    push rbx
    push rcx
    push rdi
    push r8
    push r9
    push r10
    push r15

    xor  r15, r15            ; in case of early exit -> 0 length
    movzx rax , byte [ r9 ]
    cmp al, 0
    je   .sequence_complete              ; we processed all lines

    xor r8, r8              ; sequence pos
    mov r15, 1            ; sequence len

  ; clear the potential sequence
.outer_seq_loop:
    lea rdi, [sequence]     ; the sequence is..
    mov al, '?'             ; ..set to all ?s..
    mov rcx, r15            ;..reset the length of the potential string
;    mov ecx, LINE_LEN       ;..for LINE_LEN...
    rep stosb               ;... make it so

    ; can we cover the line with the current sequence
    lea rdi, [sequence]     ; string we are building (iniitally all 0, for unrestricted) '
    xor  r10, r10           ; line_pos

.sequence_loop:
    mov  al , [r9+r10]           ;
    cmp al, '?'       ; destination is ?, it can match anything
    je   .effective_match
    mov bl, [rdi+r8]        ; our sequence vs the line
    cmp  al, bl
    je   .effective_match   ; perfect match
    cmp  bl, '?'            ; if it is unrestriced
    je   .restricting_match
    ; still here,           -> we need to increase the seq and start again
    inc  r15
    xor  r8, r8
    jmp .outer_seq_loop
.restricting_match:
    mov  [rdi+r8], al
.effective_match:
    inc  r8
    cmp  r8, r15     ; did we reach the end of the sequence
    jl   .in_sequence
    xor  r8, r8     ;  wrap the sequence position
.in_sequence:
    inc  r10
    mov  al , 10   ; line feed        ;
    cmp  al, [ r9 + r10 ]   ; did we reach the end of the sequence
    je   .sequence_complete
    mov  al , 0   ; line feed        ;
    cmp  al, [ r9 + r10 ]   ; did we reach the end of the sequence
    je   .sequence_complete
                            ; still here , go to the next char in the line
    jmp .sequence_loop
.sequence_complete:
    mov  rax, r15           ; return value in rax

    pop r15
    pop  r10
    pop  r9
    pop  r8
    pop  rdi
    pop  rcx
    pop  rbx
    ret

main:
    push rbx              ; ABI standard -- callee saved rbx rbp r12–r15 (and rsp)
    push r12              ; ABI standard -- caller saved rax rcx rdx rsi rdi r8–r11
    push r13              ; 3 pushes + return address keeps rsp 16-byte aligned
    push r14              ; 3 pushes + return address keeps rsp 16-byte aligned
    push r15              ; 3 pushes + return address keeps rsp 16-byte aligned

    xor  r14, r14         ; num lines
    mov  rdi, [rsi+8]     ; argv[1]     ; rdi = pointer to the file path
    lea  rsi, [mode]                    ; rsi = fopen mode
    call fopen wrt ..plt    ; calls fopen      with..respect..to..position..linkage..table   (we build a PIE. Position Independent Executable)
    mov  rbx, rax         ; store FILE* (callee-saved, survives calls)
    lea  r15, [lines]     ; start of lines
.next:
    mov  rdi, r15
    mov  esi, LINE_LEN     ; esi = max chars to read
    mov  rdx, rbx          ; FP into rdx (kept RBX)
    call fgets wrt ..plt   ; number of chars read => rax
    test rax, rax          ; 0 => we finished reading all the lines
    jz   .lines_read
    add  r15, LINE_LEN      ; next line
    inc  r14                ; keep track of num lines read
    jmp  .next
.lines_read:
    mov  rdi, rbx           ; done with the file handle,
    call fclose wrt ..plt   ; close it

    xor r13, r13            ; total instructions
    lea r9, [lines]         ; string we are mathing

.line_loop:
    call solve_line
    add  r13, rax
    cmp  rax, 0
    je   .done
    add r9, LINE_LEN  ; move to next line
    jmp .line_loop
.done:

    ; print solution for part 1
    lea  rdi, [fmt]
    mov  rsi, r13           ; show the number of instructions .
    xor  eax, eax
    call printf wrt ..plt


    lea  rdx, [lines]
    lea  rsi, [trimmed_lines]
    mov  rax, MAX_LINES*LINE_LEN
    call trim_arrays

    lea r9, [trimmed_lines]         ; string we are mathing
    call solve_line

    ; print solution for part 2
    lea  rdi, [fmt]
    mov  rsi, rax                   ; the number of instruction
    xor  eax, eax
    call printf wrt ..plt

    xor  eax, eax         ; return 0
    pop  r15              ; ABI call standard
    pop  r14              ; ABI call standard
    pop  r13              ; ABI call standard
    pop  r12
    pop  rbx
    ret

section .note.GNU-stack noalloc noexec nowrite progbits   ; silences a linker warning
