    default rel
    extern fopen, fgets, strtol, printf, fclose
    global main

    MAX_LINE_LEN equ 256
    MAX_NODES    equ 3000

section .rodata
    mode:   db "r", 0
    fmt:    db "%ld", 10, 0

section .bss
    line:         resb MAX_LINE_LEN     ;data to for all lines
    nodes:        resq MAX_NODES*4      ;data to for all lines          ; one qword per destination
    double_hops       resq 16           ;
    parsed_node_line: resq 8
section .text

walk_the_diagonal:
    ; rax = corner index
    ; r15 = previous pos
    ; The diagonal is 2-steps away from the current node (and we didnt visit before. and could not be directly reached fro prev
    push  rcx
    push  rdx
    push  rsi
    push  rdi
    push  r14
    push  r13
    push  r12
    push  r11
    push  r10
    push  r9
.traverse_diagonal:
    mov   r14, rax
    ; clear the double hops
    lea   rdi, [double_hops]     ; the sequence is..
    mov   rax, 0                 ; ..set to all ?s..
    mov   rcx, 16               ;..reset the length of the potential string
    rep   stosq               ;... make it so
    lea   rsi, [double_hops]

    mov   rax, r14                ; restore rax which was neeed for rep stosq
    mov   rcx, r15                ; prev_node

    mov   r9, rax                 ; node number to byte index (32 bytes apart)
    shl   r9, 5                   ; r9 has the byte offset
    xor   r15, r15
.outer_loop:
    lea   rdi, [nodes]
    mov   r14, [rdi + r9 ]
    inc   r15
    cmp   r15, 5
    je    .outer_done           ; should never get to outer_done ... it would mean going through all the nodes and not findiing the diagonal
                                ; could this point be reched from the prevous nodes

    ; can this ndoe be reached directly from prev
    lea   r13, [nodes]
    mov   r12, rcx
    shl   r12, 5                ; convert prev index to byte offset
    cmp   r14, [ r13 + r12 + 0]
    je    .inner_done
    cmp   r14, [ r13 + r12 + 8]
    je    .inner_done
    cmp   r14, [ r13 + r12 + 16]
    je    .inner_done
    cmp   r14, [ r13 + r12 + 24]
    je    .inner_done

    shl   r14, 5                ; convert indx to byte offset
    xor   rdx, rdx              ; track the number of position checked
.inner_loop:
    lea   r13, [nodes]
    mov   r12, [r13 + r14]
    inc   rdx
    cmp   rdx, 5
    je    .inner_done
    ; check if its the previous
    cmp    r12, rcx
    je     .skip
    ; check if its the rax
    cmp    r12, rax
    je     .skip
    ; now check if its alredy in the list
    xor    r11, r11
.list_loop:
    mov    r10, [ rsi+r11*8]
    cmp    r10, 0
    je     .list_loop_done_not_found
    cmp    r10, r12
    jne    .keep_looking
    ; still here, we have found the index
    mov    rax, r10
    jmp    .found
.keep_looking:
    inc    r11
    jmp    .list_loop
.list_loop_done_not_found:
    ; add it to the list
    mov    [rsi+r11*8], r12
    inc    r11
.skip:
    add    r14, 8                  ; next position on the inner
    jmp    .inner_loop
.inner_done:
    add    r9, 8                 ; move the byte offset to outer forward
    jmp    .outer_loop           ; next position on the outer

.outer_done:
    jmp     .found              ; error, should never get here
.found:
    pop   r9
    pop   r10
    pop   r11
    pop   r12
    pop   r13
    pop   r14
    pop   rdi
    pop   rsi
    pop   rdx
    pop   rcx
    ret


find_corner:
; finds a  corner in the node net. Corners are the only nodes with only 2 connecions
; rsi = nodes
; returns the node index in rax
    push rbx
    push r11
    mov  rax, 1     ; search starts from node 1 (node0 does not exist)
.corner_loop:
    mov  r11, rax
    shl  r11, 5     ; each node is 32 bytes long (4 qwords)
    mov  rbx, [rsi+r11+16]
    cmp  rbx, 0                     ; if the third slot is 0 (unused), this most be a corner
    je   .done
    inc  rax
    jmp  .corner_loop
.done:
    pop  r11
    pop  rbx
    ret

update_priority_queue:
; maintains  priority queue made of 4 unsigned qwords.
; the queue s strictly monotonic. if the new number being added already exists, it is not added
; rsi = queue
; rax =  value
    push rcx
    push rbx
    push r8
    xor  rcx, rcx      ; dst index, will eventually be 0,1,2 or 3
.find_loop:
    mov  rbx, [ rsi+rcx*8 ]
    cmp  rax, rbx
    jg  .insertion_found
    je  .done                   ; the numebr already exists
    inc  rcx
    cmp  rcx, 4
    je   .done
    jmp  .find_loop
.insertion_found:
    mov  r8, 3          ; move up to t3 items
.insertion_loop:
    cmp  rcx, r8
    je   .over_write
    mov  rbx, [ rsi + r8 * 8 - 8]
    mov  [ rsi + r8 * 8 ], rbx
    dec  r8
    jmp  .insertion_loop
.over_write:
    mov  [ rsi + rcx*8  ], rax
.done:
    pop  r8
    pop  rbx
    pop  rcx
    ret

split_parse:
; split the string pointed to by rax and return a list of integers (64but) encoded by the string.
; separators are ,-  and terminates on line feed or 0
; r14 = input
; rbx  output
; returns the number of items read in rax
    push  r14
    push  r15
    push  rcx
    push  r13

    mov   r15, r14      ; store the start of the token
    xor   r13, r13
.token_loop:
    mov   cl, [ r14 ]
    cmp   cl, 0
    je    .finished
    cmp   cl, 10
    je    .end_of_token
    cmp   cl, '-'
    je    .end_of_token
    cmp   cl, ','
    je    .end_of_token
    inc   r14
    jmp   .token_loop
.end_of_token:
    mov   [r14], byte 0         ; add terminator
    inc   r13

    mov   rdi, r15         ; rdi , start of string
    xor   esi, esi          ; esi =  NULL, dont care about where we ended up
    mov   edx, 10           ; base 10
    call  strtol wrt ..plt
    mov   [rbx],rax
    add   rbx, 8            ; next destination
    inc   r14
    mov   r15, r14          ; update token start
    jmp   .token_loop
.finished:
    mov  rax, r13
    pop  r13
    pop  rcx
    pop  r15
    pop  r14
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
    mov  r15, rax         ; store FILE* (callee-saved, survives calls)
.next:
    lea  rdi, [line]     ; start of lines
    mov  esi, MAX_LINE_LEN     ; esi = max chars to read
    mov  rdx, r15          ; FP into rdx (kept RBX)
    call fgets wrt ..plt   ; number of chars read => rax
    test rax, rax          ; 0 => we finished reading all the lines
    jz   .lines_read
    ; parse the line    ; r14 = input  ;    rbx  output
    lea  r14, [line]     ; start of lines
    lea  rbx, [parsed_node_line]
    call split_parse

    ; rax has the number o fnumbers, the first is the destination node
    lea  rbx, [parsed_node_line]
    mov  r14, rax         ; r14 has number of numners
    xor  rcx, rcx
.find_hi:
    mov  r8, [ rbx + rcx*8 ]
    inc   rcx
    cmp   rcx, rax          ; all proessed
    jne  .find_hi

    ; Update the node structure.
    ; the first number is the destination node
    lea   rbx, [parsed_node_line]
    mov   rcx, 1
    mov   r8, [ rbx ]        ; first number is the destination
    shl   r8, 5              ; 4 qwords per slot   mul by 32, ( shift lef 5 )
    lea   rsi, [nodes]
    add   rsi, r8            ; destination quadruplet is now in rsi
.dest_update_loop:
    mov   rax, [ rbx + rcx*8]
    call  update_priority_queue
    inc   rcx
    cmp  rcx, r14
    jl   .dest_update_loop
                            ; we have now update the numbers at the destination
                            ; but the links are two way, each of the destinations must also have a link to the first one
                            ;
    lea   rbx, [parsed_node_line]
    mov   rcx, 1
    mov   rax, [ rbx ]        ; first number is the destination
.dest_update_loop_2:
    mov   r8, [ rbx + rcx*8]
    inc   rcx
    shl   r8, 5              ; 4 qwords per slot   mul by 32, ( shift lef 5 )
    lea   rsi, [nodes]
    add   rsi, r8            ; destination quadruplet is now in rsi
    call  update_priority_queue
    cmp  rcx, r14
    jl   .dest_update_loop_2
    jmp  .next      ; done -> next line

.lines_read:
    mov   rdi, r15           ; done with the file handle,
    call  fclose wrt ..plt   ; close it

    ; Count the number of non-empty nodes
    lea   rsi, [nodes ]
    xor   r9, r9        ; count used nodes
    xor   r15, r15      ; curr_index
.node_counting_loop:
    mov   r13, r15      ; index as byte_offset
    shl   r13, 5
    mov   r13, [ rsi + r13]
    cmp   r13, 0
    je    .empty_node
    inc   r9
.empty_node:
    inc   r15
    cmp   r15, MAX_NODES
    jne   .node_counting_loop

    cvtsi2sd  xmm0, r9          ; number of nodes
    sqrtsd    xmm0, xmm0
    cvttsd2si r15, xmm0         ; r15 now has the side length

    ; find the corner
    lea   rsi, [nodes ]
    call find_corner

    ; rax now has the corner index
    ; r15 is square size
    ; we need to travel width/2-1 steps from the corner along the diagonal.
    mov   rbx, r15
    shr   rbx, 1                ; how many steps we need to make
    xor   r15, r15              ; prev index
walk_loop:
    mov   r14, rax              ; store current, rax gets over written by the new pos
    call  walk_the_diagonal     ; rax = corner index, r15 has previous
    mov   r15, r14

    dec   rbx
    jne   walk_loop

    ; print solution for part 1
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
