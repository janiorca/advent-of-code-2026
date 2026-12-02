default rel
extern fopen, fgets, strtol, printf, fclose
global main

section .rodata
mode:   db "r", 0
fmt:    db "%ld", 10, 0
search_space: db "roygbvroygbv"
optimal_path: db "rvbgyo", 0

section .bss
in_line:    resb 1024       ;data to receive the line from fgets
counts:     resq 6          ;counts in search space order roygbv  (init to 0)


section .text
get_index:
; sil = value to get index to
; returns distance in rax
    lea rbx, [ search_space ]
    xor rax, rax
    ; find the current
.find_start:
    cmp sil, [ rbx+rax ]
    je  .find_end
    inc rax
    jmp .find_start
.find_end:
    ret

distance_to_next:
; dil = current value
; sil = next value
; returns distance in rax
    lea rbx, [ search_space ]
    xor rax, rax
    ; find the current
.find_start:
    cmp dil, [ rbx ]
    je  .find_end
    inc rbx
    jmp .find_start
.find_end:
    inc  rax
    cmp sil, [ rbx + rax ]
    jne  .find_end
    ret

main:
    push rbx              ; ABI standard -- callee saved rbx rbp r12–r15 (and rsp)
    push r12              ; ABI standard -- caller saved rax rcx rdx rsi rdi r8–r11
    push r13              ; 5 pushes + return address keeps rsp 16-byte aligned
    push r14              ; 5 pushes + return address keeps rsp 16-byte aligned
    push r15              ; 5 pushes + return address keeps rsp 16-byte aligned

; Open file for reading
    mov  rdi, [rsi+8]     ; argv[1]     ; rdi = pointer to the file path
    lea  rsi, [mode]                    ; rsi = fopen mode
    call fopen wrt ..plt    ; calls fopen      with..respect..to..position..linkage..table   (we build a PIE. Position Independent Executable)
    mov  rbx, rax         ; store FILE* (callee-saved, survives calls)

; load the line
    lea  rdi, [in_line]     ; rdi = &in_line
    mov  esi, 1024          ; esi = max chars to read
    mov  rdx, rbx          ; FP into rdx (kept RBX)
    call fgets wrt ..plt   ; number of chars read => rax
; done with the file, close it
    mov  rdi, rbx           ; done with the file handle,
    call fclose wrt ..plt   ; close it

    lea r12, [ in_line ]    ; r12 = tracks the instruction position
    xor r13,r13             ; r13 = total distance
    lea r14, [ counts ]     ; How many times each destination has appeared
    mov dil, 'r'            ; current robot position
.advance:
    mov sil, [ r12 ]        ; get next robot position
    test sil, sil           ;
    jz .done                ; did we process all the instructions
    call distance_to_next   ; returns the distance in rax
    add r13, rax
    call get_index          ; In prep for part 2, counts the instanc (dest  pos still in sil)
    add qword [ r14 + rax*8 ], 1

    mov dil, sil            ; update current position
    inc r12                 ; uddte instruction position

    jmp .advance

.done:
    ; show results for part 1
    lea  rdi, [fmt]
    mov  rsi, r13
    xor  eax, eax
    call printf wrt ..plt

    ;There are 2 parts to anwerinng the 2nd question
    ; 1) figure out the path. between the wayppoints. There is an optimal path that goes
    ; r -> v -> b -> g -> y -> o
    ; each step adds a distance of 5 but if a waypoint is missing, the next one is taken.
    ; at each point add the (number_of_instance-1)*6 to account for the waypoint moves that move to next identical
    xor r13, r13            ; dtsnce travelled
    lea r12, [ optimal_path ]
    mov dil, 'r'            ; current robot position

.path:
    mov sil, [ r12 ]        ; next optimal position
    test sil, sil
    jz .path_done

    call get_index          ; rax has the index

    mov rax, [ r14 + rax*8 ]  ; get the counts
    test rax, rax
    jz .skip
    ; still here, we make the move
    mov rcx, rax
    sub rcx, 1
    imul rcx, 6
    add r13, rcx
    call distance_to_next
    add r13, rax
    mov dil, sil            ; move the robot to the position

.skip:
    inc r12
    jmp .path

.path_done:

    ; show results for part 1
    lea  rdi, [fmt]
    mov  rsi, r13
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
