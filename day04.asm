default rel
extern fopen, fgets, strtol, printf, fclose
global main

LINE_LEN equ 16
MAX_LINES equ 5000

section .rodata
mode:   db "r", 0
fmt:    db "%ld", 10, 0

section .bss
lines  :    resb MAX_LINES*LINE_LEN     ;data to for all lines
sequence:   resq 256                    ;the current sequence

section .text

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
    mov al, [ r9 ]
    cmp al, 0
    je   .done              ; we processed all lines

    xor r8, r8              ; sequence pos
    mov r15, 1            ; sequence len

  ; clear the potential sequence
.outer_seq_loop:
    lea rdi, [sequence]     ; the sequence is..
    mov al, '?'             ; ..set to all ?s..
    mov ecx, LINE_LEN       ;..for LINE_LEN...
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
    add r13, r15      ; keep track of total number of instructions
    add r9, LINE_LEN  ; move to next line
    jmp .line_loop

.done:


    lea  rdi, [fmt]
    mov  rsi, r13           ; show the number of instructions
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
