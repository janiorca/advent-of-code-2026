default rel
extern fopen, fgets, strtol, printf, fclose
global main

section .rodata
mode:   db "r", 0
fmt:    db "%ld", 10, 0

section .bss
in_line:    resb 1024       ;data to receive the line from fgets
in_map:     resb 65536   ;the maps

section .text

main:
    push rbx              ; ABI standard -- callee saved rbx rbp r12–r15 (and rsp)
    push r12              ; ABI standard -- caller saved rax rcx rdx rsi rdi r8–r11
    push r13              ; 5 pushes + return address keeps rsp 16-byte aligned
    push r14              ; 5 pushes + return address keeps rsp 16-byte aligned
    push r15              ; 5 pushes + return address keeps rsp 16-byte aligned

    mov  rdi, [rsi+8]     ; argv[1]     ; rdi = pointer to the file path
    lea  rsi, [mode]                    ; rsi = fopen mode
    call fopen wrt ..plt    ; calls fopen      with..respect..to..position..linkage..table   (we build a PIE. Position Independent Executable)
    mov  rbx, rax         ; store FILE* (callee-saved, survives calls)
    xor  r15, r15         ; map edge size
    lea  r14, [ in_map ]    ; rbx is the curr_map pointer
.next_line:
;    lea  rdi, [in_line]     ; rdi = &in_line
    mov  rdi, r14
    mov  esi, 256          ; esi = max chars to read
    mov  rdx, rbx          ; FP into rdx (kept RBX)
    call fgets wrt ..plt   ; number of chars read => rax
    test rax, rax          ; 0 => we finished reading all the lines
    jz   .lines_read
    ; read something
    test r15, r15           ; do we know the dimension
    jnz .size_knwon
.find_length:
    inc  r15                ; still here, the first line -> work out the length
    mov  al, [ r14 + r15 ]  ; r15 is the legnth, by end of loop it will have the side length
    cmp  al, 0x0a           ; test for line feed
    jne  .find_length
.size_knwon:
    add  r14, r15           ; move destination along
    jmp  .next_line
.lines_read:
    mov  rdi, rbx           ; done with the file handle,
    call fclose wrt ..plt   ; close it

    lea  r14, [ in_map ]    ; rbx is the curr_map pointer
    xor rsi, rsi                 ; number of square
    xor r8, r8              ; top left y1 = r8
.loop_y:
    xor r9, r9              ; top left x1 = r9
.loop_x:
    mov r12, 1              ; square size
.loop_squares:
    mov r10, r8             ; bottom right x and y, y2 r10, x2 = r11,
    add r10, r12
    mov r11, r9             ; bottom right x and y
    add r11, r12
    cmp r10, r15
    jge .squares_done
    cmp r11, r15
    jge .squares_done

    ; top row
    mov rcx, r8             ; get index for top left..  mul y
    imul rcx, r15            ; with map size
    add rcx, r9             ;
    movzx eax, byte [ r14 + rcx]
    sub  rcx, r9            ; undo left x
    add  rcx, r11           ; ad rightx
    movzx ebx, byte [ r14 + rcx]
    add eax, ebx

    ; bottom row
    mov rcx, r10             ; get index for top left..  mul y
    imul rcx, r15            ; with map size
    add rcx, r9             ;
    movzx ebx, byte [ r14 + rcx]
    add eax, ebx
    sub  rcx, r9            ; undo left x
    add  rcx, r11           ; ad rightx
    movzx ebx, byte [ r14 + rcx]
    add eax, ebx

    ; if the sum of  all the corner is right, they define a square
    cmp eax, 140            ; 4 * '#'
    jne .not_square
    inc rsi                 ; track th number of found squares
.not_square:
    inc r12
    jmp .loop_squares       ; go tor the next square iteration
.squares_done:
    ; finished with the growin square

    inc  r9                 ;move along the x-axis
    cmp r9, r15            ; have we reached the end
    jne  .loop_x
                            ; still her, must have reached the end of the x
    xor r9,r9               ; reset x
    inc r8                  ; move to next y
    cmp r8, r15             ; have we reached the end
    jne .loop_y             ;

    ; show results for part 1
    lea  rdi, [fmt]
    mov  rsi, rsi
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
