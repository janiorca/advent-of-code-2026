# rasm: a register-allocating NASM front end

**Status:** v1 implemented (milestones M0–M4, §12). This document describes the
language and the design; where the implementation made a choice the draft left
open, the text says what was built.
**Name:** `rasm`. **Source extension:** `.rasm`. **Output:** plain NASM `.asm`.
**Code:** `rasm/` in this repository (see `rasm/README.md` for usage).

---

## 1. Summary

`rasm` is a thin layer on top of NASM. You still write x86-64 instructions,
one per line, in NASM syntax. The tool takes over three jobs that are
mechanical, easy to get wrong and tedious to keep in sync by hand:

1. **C ABI calls.** `call printf(fmt, n)` becomes the right argument moves,
   `xor eax, eax` for varargs, `wrt ..plt` and 16-byte stack alignment.
2. **Register preservation for local functions.** A `proc … endproc` block gets
   exactly the `push`/`pop` it needs at entry and exit, worked out from the
   registers it actually uses.
3. **Register allocation.** Inside a proc you declare named variables
   (`var fp, max, n`) and use them as instruction operands. The tool assigns
   them to physical registers using liveness analysis.

Anything `rasm` doesn't recognise passes through unchanged, so raw NASM is
always available as an escape hatch. The output is readable NASM that a person
could have written, and you assemble, link and debug it with the existing
`nasm`/`gcc`/`gdb` toolchain.

---

## 2. Motivation (from this repo)

The hand-written solutions in this repo show the cost of doing these jobs by
hand:

| Observation | Where |
|---|---|
| `main` always pushes all five callee-saved registers (rbx, r12–r15), whether or not it uses them. The alignment comments drift ("3 pushes" next to 5 pushes). | every day |
| `get_index` and `distance_to_next` write `rbx`, which is callee-saved, without saving it. Today this works only because `main` stops needing `rbx` after `fclose`. | `day02.asm` |
| `top_three`/`bottom_three` write r12, r13 and r15 without saving them. That is safe only because of how `main` happens to use them. | `day01.asm` |
| `solve_line` takes its argument in `r9` and `trim_arrays` takes theirs in `rdx/rsi/rax`: a private calling convention for each function, recorded only in comments. To be safe, `solve_line` pushes and pops 7 registers. | `day04.asm` |
| The variable-to-register mapping lives in comments (`; r13 = total distance`) and has to be remembered across the whole function. | all |
| Every libc call repeats the same steps: `wrt ..plt`, argument placement and `xor eax, eax` for varargs. | all |

None of this is hard. It is bookkeeping, and a tool that sees the whole
function can do it exactly.

---

## 3. Goals and non-goals

### Goals
- **NASM superset.** A valid `.asm` file is a valid `.rasm` file and passes through unchanged.
- **Predictable output.** Output is deterministic: the same input always gives byte-identical output, so diffs stay stable. Every generated line can be traced to a source line.
- **Debuggable.** `gdb`/CLion step through the `.rasm` source, not the generated file, via NASM `%line` directives. Every proc gets a header comment showing where each variable lives.
- **Fails loudly.** If allocation is impossible or a construct is ambiguous, `rasm` stops with an error that names the line and the live variables. It never silently produces wrong code.
- **Small.** About 2–3k lines in one tool, with no dependencies beyond the language's standard library.

### Non-goals (v1)
- No expression language (`a = b + c*4`). This stays assembly.
- No optimisation beyond the allocation itself: no scheduling, no peephole passes apart from a few trivial move eliminations.
- No floating point / XMM arguments. The design leaves room for them (§13).
- Only the System V AMD64 ABI (Linux). Win64 is a possible later backend.
- No register spilling in v1: running out of registers is a clear error (§6.4.8).
- No expansion of NASM multi-line macros inside procs (§5.8).

---

## 4. Target and assumptions

- x86-64 Linux, System V AMD64 ABI, NASM ≥ 2.15, linked with `gcc` as a PIE (the current makefile setup).
- `default rel` is assumed. By default, calls to externs get `wrt ..plt` (`--no-pie` turns this off).
- Output must assemble with the repo's existing flags: `-f elf64 -g -F dwarf`.

---

## 5. Source language

### 5.1 Pass-through

Each line is classified as either a **rasm directive** (`extern C`, `proc`,
`endproc`, `var`, `stack`, `return`, or `call` with a parenthesised argument
list) or **plain NASM**. Plain NASM outside a proc is copied verbatim, comments
included. Plain NASM inside a proc is copied with variable names replaced by
registers (§5.4).

Data sections, `equ`, `%define`, `section`, `global` and `extern` all pass
through unchanged.

### 5.2 Extern C signatures

```nasm
extern C fopen(ptr, ptr) -> ptr
extern C fgets(ptr, i32, ptr) -> ptr
extern C strtol(ptr, ptr, i32) -> i64
extern C printf(ptr, ...) -> i32
extern C fclose(ptr) -> i32
extern C exit(i32) -> noreturn
```

Each line emits a plain `extern name` and records the signature.

**Types:** `i8 u8 i16 u16 i32 u32 i64 u64 ptr`, `...` (varargs, must come last),
and the return-only types `void` and `noreturn`. `f32`/`f64` are reserved for
later versions and rejected in v1.

The signature determines:
- how many argument registers are used (and whether there are too many),
- the width used to load each argument (§6.2),
- whether `al` must be set (varargs),
- how the return value is widened into the destination variable,
- for `noreturn`: that control does not continue after the call (matters for liveness).

A plain `extern foo` (no `C`, no signature) is allowed. Calling it with
parentheses produces a warning and treats every argument as `i64`, without
varargs.

### 5.3 Procs

```nasm
proc distance_to_next(cur: u8, nxt: u8) -> i64
    ...
endproc

export proc main(argc: i32, argv: ptr) -> i32
    ...
endproc
```

- `proc` emits the label. `export proc` also emits `global name`.
- Parameters are variables (§5.4) that arrive in the SysV argument registers
  (`rdi, rsi, rdx, rcx, r8, r9`, in that order). A local proc therefore uses
  the same convention as C. It can be called from C, can call C, and needs no
  second calling-convention implementation.
- A parameter can be pinned to a specific register:
  `proc trim(src: ptr @ rdx, dst: ptr @ rsi, len @ rax)`. This gives the proc a
  **custom convention** (useful when porting code like `day04`'s `trim_arrays`).
  A proc with any pinned parameter can only be called from `.rasm` code, and
  the tool warns if it is `export`ed.
- Optional save policy, `proc foo(...) preserves all`. The proc then saves
  **every** register it writes, except the return register and the registers
  holding its parameters, instead of only the ABI callee-saved ones. This
  matches the "a helper leaves no trace" style of `day04`'s `solve_line`, and
  callers may then assume that nothing is clobbered.
- Non-local labels are not allowed inside a proc (they would break NASM's
  `.local` label scoping). Use `.labels`.
- `return [operand]`: puts the operand in `rax`/`eax`/… according to the
  return type, then jumps to the proc's single epilogue. A plain `ret` inside
  a proc is treated as `return` with no value.
- Reaching `endproc` counts as `return`. The tool warns if the proc has a
  non-void return type and some path falls through.

### 5.4 Variables

```nasm
    var fp: ptr, n, max          ; type defaults to i64
    var c: u8
    var count @ rcx              ; pinned (rare; e.g. for rep stosb, shl x, cl)
```

- Declarations may appear anywhere in the proc. Their **scope is the whole
  proc**, as with C function-level scope. Where a variable is declared does
  not matter. Its **live range** comes from liveness analysis, so
  declaring many short-lived variables costs nothing: only variables that are
  live at the same time need different registers.
- A variable's type sets its **default width**. `c: u8` allocated to `rbx`
  appears as `bl` wherever `c` is used.
- Variable names must not be register names (`ch`, `al`, …) or NASM operand
  keywords (`byte`, `rel`, …), and must not shadow a module-level label,
  constant, extern or proc.
- **Views** select another width explicitly: `x.b`, `x.w`, `x.d`, `x.q`. For
  example `movzx x.d, byte [p]` or `mov n.d, 256`. Declaring a label called
  `x.b` in a proc that has a variable `x` is an error.
- **Inside a memory operand** (`[base + i*8]`) a variable always appears under
  its 64-bit name, because addresses need 64-bit registers. If the upper bits
  are dirty, that is the user's problem, as in hand-written code. Writing a
  32-bit view zero-extends, so `mov i.d, …` is safe.
- Variables and data labels share one namespace inside a proc. A variable
  whose name matches a data label is an error.

### 5.5 Stack locals

```nasm
    stack buf: 256               ; bytes; default align 8
    stack tmp: 16 align 16
```

`buf` is replaced by its frame address: `lea rdi, [buf]` → `lea rdi, [rsp+8]`.
In a call argument, `buf` becomes the address. The tool lays out the frame
(§6.3), and a `stack` local is never put in a register.

### 5.6 Calls

```nasm
    call fopen([argv+8], mode) -> fp
    call printf(fmt, n)
    call fgets(buf, 256, fp) -> n
    call solve_line(line) -> cnt
    call raw_helper              ; plain NASM call, no parentheses
```

Allowed argument forms:

| Form | Meaning | Lowered to |
|---|---|---|
| `x` (variable) | the variable's value | `mov argreg, xreg` (omitted if they are the same) |
| `rbx`, `r9d`, … | a physical register's value | `mov` |
| `42`, `'a'`, `LINE_LEN*2` | immediate or constant expression | `mov r32, imm` / `xor r32, r32` for 0 / `mov r64, imm` if it doesn't fit in 32 bits |
| `label` (data or code label) | **address** of the label, as with C arrays | `lea argreg, [label]` |
| `buf` (stack local) | address of the local | `lea argreg, [rsp+off]` |
| `[mem]` | value loaded from memory | `mov argreg, [mem]` (width follows the parameter type) |
| `&[mem]` | address of a memory operand | `lea argreg, [mem]` |

`-> dst` stores the result. `dst` can be a variable, a physical register or a
memory operand. An omitted `-> dst` discards the result.

**Plain `call target`** (no parentheses) passes through. The allocator assumes
it clobbers all caller-saved registers, unless the target is a proc in this
file, in which case its known save policy is used (§6.3).

### 5.7 Physical registers inside procs

Raw instructions in a proc can name physical registers directly
(`rep stosb`, `div`, `shl x, cl`, `syscall`). Rule for v1:

> A physical register that a proc names **explicitly or implicitly**
> (through the instruction table, §6.4.2) is **reserved for the whole proc**.
> The allocator never assigns a variable to it.

This is coarse but predictable. With 14 allocatable registers it rarely matters
at Advent of Code scale. It can be relaxed later to per-instruction precision
(§13).

The registers used internally by a `call f(...)` expansion (argument registers,
`rax`) are **not** reserved this way. They are modelled precisely at each call
site (§6.4.4).

`rsp` is never allocatable. `rbp` is allocatable as an ordinary callee-saved
register (there is no frame pointer, since all frame accesses are relative to `rsp`).

### 5.8 Macros

NASM single-line constants (`%define`, `equ`) are fine anywhere. A multi-line
macro invoked inside a proc is opaque to the analyser. The tool treats it like
an unknown instruction (§6.4.2) and warns, and variable names in its arguments
are **not** substituted (it errors if one appears). Macros outside procs pass
through unchanged.

### 5.9 Grammar summary

```
extern-c   := "extern" "C" NAME "(" [type {"," type}] ["," "..."] ")" ["->" rtype]
proc       := ["export"] "proc" NAME "(" [param {"," param}] ")" ["->" type] ["preserves" ("all"|"abi")]
param      := NAME [":" type] ["@" REG64]
var        := "var" vdecl {"," vdecl}
vdecl      := NAME [":" type] ["@" REG64]
stack      := "stack" NAME ":" CONSTEXPR ["align" CONSTEXPR]
call       := [LABEL ":"] "call" TARGET "(" [arg {"," arg}] ")" ["->" dest]
return     := "return" [operand]
endproc    := "endproc"
operand    := NASM operand where NAME may be a variable, a stack local or NAME.(b|w|d|q)
```

---

## 6. Code generation

### 6.1 ABI model (SysV AMD64)

| | Registers |
|---|---|
| Integer args | `rdi, rsi, rdx, rcx, r8, r9`, then stack (right-to-left) |
| Return | `rax` (and `rdx` for 128-bit; not supported in v1) |
| Callee-saved | `rbx, rbp, r12, r13, r14, r15` (+ `rsp`) |
| Caller-saved (clobbered by any call) | `rax, rcx, rdx, rsi, rdi, r8, r9, r10, r11` |
| Stack | `rsp ≡ 0 (mod 16)` at the `call` instruction, so `rsp ≡ 8` on entry |
| Varargs | `al` = upper bound on vector registers used (always 0 in v1) |
| Narrow args/returns | upper bits are **undefined**: the callee must use the declared width |

The ABI model is a single table in the code. A Win64 backend would replace it.

### 6.2 Lowering `call f(args) -> dst`

1. **Look up the signature.** Check the argument count: an error if it is
   wrong, or if it is below the fixed count for varargs.
2. **Assign each argument a destination**, in signature order:
   `rdi, rsi, rdx, rcx, r8, r9`. More than 6 is an error in v1; stack
   arguments come in M5.
3. **Build a parallel move**, {argreg ← source}. Sources can read registers
   that other moves overwrite. For example, `fopen([argv+8], mode)` with
   `argv` in `rsi` needs `rdi ← [rsi+8]` to run before `rsi ← &mode`.
   Resolve it with the standard algorithm:
   - Emit any move whose destination is not read by another pending move. Repeat.
   - What remains is a set of cycles. Break each one with `xchg`, or with a
     scratch register (`r11`, or `r10` if `r11` is itself in the cycle).
   - Run register-to-register moves before `lea`/immediate loads where that
     allows more moves to be emitted. Load immediates last.
4. **Width:** a parameter of type `i32`/`u32` takes immediates as `mov e?x, imm`
   (and 0 as `xor e?x, e?x`). Register sources move at 64 bits; the upper bits
   don't matter to the callee.
5. **Varargs:** when the signature has `...`, emit `xor eax, eax` **after**
   all argument moves, because a source may live in `rax`.
6. **Alignment:** the frame layout (§6.3) guarantees `rsp ≡ 0 (mod 16)` at
   every call site. Pushes and pops written by hand inside the proc are
   tracked (§6.3.4).
7. **Emit** `call f wrt ..plt` for externs (PIE mode) and `call f` for procs
   and local labels.
8. **Result:** if `dst` is given, move `rax` (at the width of the return type)
   into it, widening when the destination is wider:
   - `i8/i16/i32` → `movsx`/`movsxd dst, al/ax/eax`
   - `u8/u16` → `movzx dst.d, al/ax`; `u32` → `mov dst.d, eax`
   - `i64/u64/ptr` → `mov dst, rax` (omitted if `dst` is `rax`)
9. **Liveness effect** (§6.4.4): the call **uses** the argument registers it
   fills, **defines** `rax`, and **clobbers** every caller-saved register (or
   the callee's narrower clobber set, for `preserves all` procs).

### 6.3 Prologue, epilogue and frame

#### 6.3.1 Save set
- `preserves abi` (default): save set = callee-saved registers ∩ registers the
  proc writes, whether as allocated variables, physical registers written
  explicitly or registers written implicitly.
- `preserves all`: save set = all registers the proc writes, minus the
  return register (if the return type is not `void`) and minus parameter
  registers.
- `export proc main` is not special: it follows the same rule.

#### 6.3.2 Frame layout (higher addresses at top)

```
[return address]          ; rsp ≡ 8 (mod 16) on entry
push <save set, fixed order: rbx rbp r12 r13 r14 r15 then others>
sub  rsp, F               ; F = stack locals + padding, chosen so that
                          ;     (8 + 8*|saves| + F) ≡ 0 (mod 16)
```
Stack locals are placed above any outgoing-argument area, sorted by
alignment, at offsets `[rsp+k]`. When `F = 0`, `sub`/`add` are omitted.

#### 6.3.3 Single epilogue
Every `return` (and `ret`, and falling into `endproc`) jumps to
`.rasm_exit`, which runs `add rsp, F`, then the pops in reverse order, then
`ret`. Two small simplifications:
- If the epilogue is empty (no saves, `F = 0`), each `return` becomes `ret`
  inline and no exit label is emitted.
- A `return` that immediately precedes `endproc` falls through without a `jmp`.

#### 6.3.4 Hand-written push/pop inside a proc
These are allowed, for example around a raw block. The tool tracks the push
depth along the control-flow graph:
- the depth must agree wherever paths join (otherwise it is an error),
- it must be 0 at `return`,
- an odd depth at a `call f(...)` gets a `sub rsp, 8`/`add rsp, 8` pair
  around the call,
- `[rsp+k]` offsets of stack locals are adjusted by the current depth.

### 6.4 Register allocation

#### 6.4.1 IR
Each proc body becomes a list of instructions. Each instruction records its
operands, which variables and physical registers it reads and writes, and its
control-flow kind (fallthrough, jump, conditional jump, return, or `noreturn`
call). `call f(...)` becomes a single pseudo-instruction until the move
lowering has run.

#### 6.4.2 Instruction table
A data table (one entry per mnemonic) lists:
- the role of each operand: `R` read, `W` write, `RW`, and conditional write
  (`cmovcc`, `setcc` on a partial register): treated as `RW`,
- implicit reads and writes (`rep stos*`: rdi, rcx, rax → rdi, rcx;
  `div/idiv`: rdx:rax; `mul`/one-operand `imul`; `cqo`/`cdq`: rax → rdx;
  `shl/shr/sar/rol/ror r, cl`: rcx; `syscall`: clobbers rcx, r11; `cpuid`;
  `rdtsc`, …),
- the control-flow kind.

Width rules: writing an 8- or 16-bit view **merges** into the register, so it
is a read+write for liveness. Writing a 32-bit view zero-extends, so it is a
full definition.

**Unknown mnemonic:** it is treated conservatively: first operand `RW`, all
others `R`, and all caller-saved registers clobbered. The tool warns once per
mnemonic. A conservative guess can only lengthen live ranges, never shorten
them, so it is always safe.

Start the table with the ~60 mnemonics that appear in this repo, and grow it
as needed.

#### 6.4.3 CFG and liveness
- Basic blocks are split at labels and after jumps, returns and `noreturn` calls.
- Jump targets are resolved to the proc's local labels. A jump to anything
  else (a global label or another proc) is treated as an exit. A `jmp reg`
  (computed jump) is an error inside procs in v1.
- Standard backward dataflow iterates to a fixpoint:
  `live_in = use ∪ (live_out − def)`, `live_out = ∪ live_in(succ)`.
- **Live-in at entry** must contain only parameters. Any other variable there
  is "possibly read before written" (§8).

#### 6.4.4 Interference
Variable nodes interfere if one is defined while the other is live, with
the usual exception that `mov a, b` does not make `a` and `b` interfere
(this lets the allocator coalesce them).

Constraints added as edges to precoloured nodes:
- Every reserved physical register (§5.7) interferes with every variable.
- A variable **live across a call** interferes with every register the
  callee clobbers. For extern calls this is all caller-saved registers, so the
  variable must go in a callee-saved register.
- At the argument-move point of a call, variables still live interfere
  with the argument registers being written. At the result point, they
  interfere with `rax`.

#### 6.4.5 Hints (preferences, not constraints)
- Parameter → its arrival register.
- A variable passed as argument *k* → that argument register.
- `-> dst` → `rax`, and `return x` → `rax`.
- `mov a, b` → a and b prefer the same register.

#### 6.4.6 Colouring
Procs are small (tens of variables), so a simple deterministic greedy
algorithm is enough:
1. Order the variables: pinned first, then those live across calls, then the
   rest. Within each group, highest interference degree first, ties broken by
   source order of declaration.
2. For each variable, choose the first register that does not conflict, in
   this order:
   1. a satisfied hint (the one with the most weight). Registers that
      still-uncoloured neighbours are hinted towards count against a
      candidate, so a returned variable is not pushed out of `rax` by an
      unrelated one coloured earlier,
   2. for variables **not** live across a call: caller-saved
      `rax rcx rdx rsi rdi r8 r9 r10 r11` (they cost no push/pop),
   3. callee-saved `rbx r12 r13 r14 r15 rbp` (the first use of each costs one push/pop pair).
3. Variables that are never live, such as an unused `argc`, get no register.

#### 6.4.7 Rewriting
Substitute registers at the right width (§5.4). Delete any `mov r, r` that the
substitution produces. Lower the call pseudo-instructions (§6.2) now that
every location is known.

#### 6.4.8 Failure (v1)
When there is no register for a variable, it is an error. The message shows
the line where pressure peaks and the variables live there:

```
day05.rasm:42: error: proc 'scan' runs out of registers for 'best' (14 allocatable)
  live: base, i, j, w, h, acc, best, ...
  7 of them live across calls (base, i, ...); 6 callee-saved registers available
  reserved by explicit register use: rcx (line 30), rdi (line 30)
  hint: shorten a live range, keep a value in a 'stack' local, or avoid naming registers directly in this proc
```

Spilling comes in M5.

### 6.5 Emission

- **Proc header comment**, so the output can be read at a glance and stepped
  through in gdb:
  ```
  ; rasm: main | argv=rsi fp=rbx max=r12 n=rax base=rcx | saves rbx r12 | frame 8
  ```
- **`%line` directives** map output lines back to `.rasm` source lines so that
  the DWARF line table points at the `.rasm` file. Every instruction a
  `call(...)` expands into maps to the same source line (increment 0), and
  pass-through regions use runs with increment 1. A directive is only emitted
  where the mapping changes. `--no-line` turns this off, for reading the
  output directly. *Verified with NASM 2.16 and gdb: breakpoints, stepping
  and backtraces show `.rasm` lines.* Note NASM's semantics: after
  `%line N+M file` the next line is numbered `N+M`, so rasm writes
  `%line (L-M)+M` to give the next line the number `L`.
- `--annotate` adds the original source line as a comment after each
  generated line.
- **Debug information** (implemented after v1). NASM's `-g` only describes
  lines, so rasm writes the DWARF 4 sections itself, as NASM data with
  `..@rasm_*` address labels (assemble without `-g`):
  - `.debug_line`: a row at the first instruction of each source line, and
    `prologue_end` at the first body line of each proc, so function
    breakpoints stop after the prologue;
  - `.debug_info`: one compile unit (language C99, so debuggers evaluate
    expressions with C syntax) with a subprogram per proc. Parameters and
    variables have location lists built from the allocator's live sets: a
    variable is described in its register over the lines where it is live,
    and is `<optimized out>` elsewhere. Parameters sit in their arrival
    registers on the header line. Stack locals are arrays at a fixed offset
    from the CFA (`DW_OP_fbreg`);
  - `.debug_loc`: the location lists;
  - `.debug_frame`: CFI from markers the compiler emits at every stack
    pointer change (prologue pushes and `sub`, body `push`/`pop`, call
    padding, epilogue), so unwinding and outer frames are exact.

  Verified with `llvm-dwarfdump --verify` and gdb (CLI and MI): locals,
  arguments, expressions, backtraces through padded calls, and stack locals.
  `--no-dwarf` falls back to `%line` with NASM's `-g`.
- **gdb script** (optional, `--gdb-script`): a Python script in
  `.debug_gdb_scripts` with the same per-line map, providing `$v_<name>`
  convenience variables and `rasm-vars`. Mainly useful with `--no-dwarf`.
- The `.note.GNU-stack` section is emitted if the source doesn't already have it.

---

## 7. Worked examples

### 7.1 `day01` main, rewritten

Source (`day01.rasm`, excerpt):

```nasm
default rel
extern C fopen(ptr, ptr) -> ptr
extern C fgets(ptr, i32, ptr) -> ptr
extern C strtol(ptr, ptr, i32) -> i64
extern C printf(ptr, ...) -> i32
extern C fclose(ptr) -> i32

section .rodata
mode:   db "r", 0
fmt:    db "%ld", 10, 0

section .bss
in_line:    resb 256
instances:  resq 1024
highest:    resq 1

section .text

export proc main(argc: i32, argv: ptr) -> i32
    var fp: ptr, n, max, base
    call fopen([argv+8], mode) -> fp
    xor  max, max
.next:
    call fgets(in_line, 256, fp) -> n
    test n, n
    jz   .lines_read
    call strtol(in_line, 0, 10) -> n
    cmp  n, max
    cmovg max, n
    lea  base, [instances]
    inc  qword [base + n*8]
    jmp  .next
.lines_read:
    call fclose(fp)
    mov  [highest], max
    call top_three() -> n
    call printf(fmt, n)
    call bottom_three() -> n
    call printf(fmt, n)
    return 0
endproc
```

Allocation:
- `fp` and `max` are live across calls, so they get callee-saved `rbx` and `r12`.
- `n` is never live across a call and has an `rax` hint (call results), so it gets `rax`.
- `base` is short-lived and not across a call. It gets the first free
  caller-saved register, `rcx`.
- `argv` has an `rsi` hint and dies at the first call, so it stays in `rsi`.
- `argc` is never live and gets no register.

Generated output (`--no-line`), exactly as `rasm build` produces it:

```nasm
global main
main:    ; rasm: main | argv=rsi fp=rbx n=rax max=r12 base=rcx | saves rbx r12 | frame 8
    push rbx
    push r12
    sub rsp, 8
    mov rdi, [rsi+8]
    lea rsi, [mode]
    call fopen wrt ..plt
    mov rbx, rax
    xor  r12, r12
.next:
    mov rdx, rbx
    lea rdi, [in_line]
    mov esi, 256
    call fgets wrt ..plt
    test rax, rax               ; NULL => all lines read
    jz   .lines_read
    lea rdi, [in_line]
    xor esi, esi
    mov edx, 10
    call strtol wrt ..plt
    cmp  rax, r12             ; track the highest number seen
    cmovg r12, rax
    lea  rcx, [instances]
    inc  qword [rcx + rax*8]
    jmp  .next
.lines_read:
    mov rdi, rbx
    call fclose wrt ..plt
    mov  [highest], r12
    call top_three
    mov rsi, rax
    lea rdi, [fmt]
    xor eax, eax
    call printf wrt ..plt
    call bottom_three
    mov rsi, rax
    lea rdi, [fmt]
    xor eax, eax
    call printf wrt ..plt
    xor eax, eax
    add rsp, 8
    pop r12
    pop rbx
    ret
```

Notes: the varargs `xor eax, eax` comes after `mov rsi, rax`, because the
result in `rax` is still a pending source; the final `return 0` falls straight
into the epilogue, so no `.rasm_exit` label is needed. Alignment: 8 (return
address) + 16 (two pushes) + 8 = 32.

This is essentially the hand-written `main`, minus three unnecessary
push/pop pairs, and the alignment is computed rather than commented.

### 7.2 `day02` `distance_to_next`, as a proc

```nasm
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
```

```nasm
distance_to_next:   ; rasm: distance_to_next | cur=dil nxt=sil p=rcx d=rax | saves - | frame 0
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
```

The hand-written version used `rbx`, a callee-saved register it never saved.
Here the allocator picks `rcx`, so no save is needed and the latent bug is
gone. The epilogue is empty, so `return` becomes an inline `ret`.

### 7.3 Parallel-move cycle

```nasm
    ; a is in rsi, b is in rdi (e.g. both were parameters)
    call memcmp_like(a, b, 16) -> r
```
The arguments need `rdi ← rsi` and `rsi ← rdi`, which is a cycle:
```nasm
    mov  edx, 16          ; independent moves first
    xchg rdi, rsi         ; then the cycle is broken with xchg
    call memcmp_like wrt ..plt
```

---

## 8. Diagnostics

| Level | Diagnostic |
|---|---|
| error | allocation failed (§6.4.8) |
| error | wrong argument count; more than 6 args (v1); `f32/f64` (v1) |
| error | push depth differs where paths join, or is non-zero at `return` |
| error | non-local label inside a proc; `jmp reg` inside a proc |
| error | variable used in a multi-line macro argument |
| warning | **variable possibly read before written** (live-in at entry, not a parameter) |
| warning | **caller-saved physical register read after a call without being redefined**, e.g. using `rcx` after `call printf(...)` |
| warning | **RIP-relative operand with an index register**, e.g. `[instances + rax*8]` under `default rel`. This can't be encoded RIP-relative and breaks PIE linking. Load the base with `lea` first. |
| warning | non-void proc can reach `endproc` without `return` |
| warning | unknown mnemonic, analysed conservatively |
| warning | exported proc with pinned (non-ABI) parameters |
| note | variable is written but never read (dead store) |

### 8.1 Lint mode for plain `.asm`

`rasm lint file.asm` runs the analysis passes on raw NASM without rewriting
it. In a `.text` section, each non-local label up to the next one counts as a
function. Calls between functions in the same file use the callee's actual
clobber set (registers it writes minus registers it pushes, to a fixpoint), so
private conventions such as day04's `r9` argument to `solve_line` are not
reported. It reports:
- callee-saved registers written but not saved (on this repo it flags exactly
  `day02`'s `get_index`/`distance_to_next` → `rbx` and `day01`'s
  `top_three`/`bottom_three` → r12/r13/r15, and nothing in day03/day04),
- misaligned stacks at calls (by counting push/pop/sub/add), for calls to
  externs and to local functions that themselves call out,
- caller-saved registers read after a call,
- libc calls missing `wrt ..plt` in PIE mode, and `al` not set before calls to
  varargs functions (declared with `...` or well-known libc ones),
- memory operands that combine a label with a register (not PIE-safe).

Lint mode comes almost for free once the CFG, liveness and instruction-table
code exists, and it is useful right away on the existing files.

---

## 9. Architecture

```
            .rasm
              │
   ┌──────────▼──────────┐
   │ 1. Lexer / line     │  label | mnemonic | operands | comment
   │    parser           │  (strings, char literals, ';' inside strings)
   └──────────┬──────────┘
   ┌──────────▼──────────┐
   │ 2. Module pass      │  extern C signatures, proc signatures (forward
   │                     │  references OK), data labels, equ constants
   └──────────┬──────────┘
              │  for each proc:
   ┌──────────▼──────────┐
   │ 3. Proc IR builder  │  vars, stack locals, operand roles via
   │                     │  instruction table, call pseudo-instructions
   ├─────────────────────┤
   │ 4. CFG + liveness   │
   ├─────────────────────┤
   │ 5. Interference +   │  constraints, hints, greedy colouring
   │    allocation       │
   ├─────────────────────┤
   │ 6. Frame + saves    │  save set, stack layout, alignment, push depth
   ├─────────────────────┤
   │ 7. Rewrite + lower  │  substitution, parallel moves, call/return lowering
   └──────────┬──────────┘
   ┌──────────▼──────────┐
   │ 8. Emitter          │  NASM text, %line, header comments
   └──────────┬──────────┘
              ▼
            .asm  ──► nasm ──► gcc ──► gdb (source = .rasm)
```

Module layout (as built):

```
rasm/
  rasm.py           # entry point: python3 rasm/rasm.py build|explain|lint
  rasmc/
    lexer.py        # line lexer, operand splitting, tokenizer, integer literals
    regs.py         # register names, views, ABI register classes
    abi.py          # value types
    isa.py          # instruction table (data): operand roles, implicit registers
    front.py        # module parsing: extern C, proc, var, stack; symbol tables
    analysis.py     # operand classification and per-instruction effects
    compile.py      # per proc: IR, CFG, liveness, interference, colouring,
                    #   validation, frame layout, call/return lowering, emission
    pmove.py        # parallel move resolution (xchg / scratch for cycles)
    emit.py         # whole-module output, %line rendering, explain
    dwarf.py        # DWARF 4: line table, variables, location lists, CFI
    gdbscript.py    # optional embedded gdb script ($v_<name>, rasm-vars)
    lint.py         # ABI checks on plain NASM and on proc bodies
    diag.py         # diagnostics
    cli.py
  examples/         # days 01-04 ported to .rasm
  tests/            # pytest: pmove, diagnostics/golden, features, examples, lint, fuzz
    harness/        # canary shim (asm) and C driver for the fuzz tests
  Makefile
  SPEC.md
```

**Implementation language:** Python 3.11+, standard library only.
The work is mostly text and small graphs, Python needs no build step in the
makefile, and running it on a whole Advent of Code day takes milliseconds.
Rust is the alternative if you want the tool itself to be a learning project
(a single static binary and nicer enums for the IR), at roughly twice the code.

Actual size: about 2.6k lines of Python for the tool and 1k for the tests.

---

## 10. CLI and build integration

```
python3 rasm/rasm.py build day05.rasm -o day05.gen.asm  [--no-line] [--annotate] [--no-pie] [-W]
python3 rasm/rasm.py explain day05.rasm                 # per proc: var -> register, saves, frame
python3 rasm/rasm.py lint day01.asm [more.asm ...]      # analyse plain NASM (§8.1)
```

The repository makefile builds `dayNN.rasm` through a generated, gitignored
`dayNN.gen.asm`; hand-written `dayNN.asm` files build exactly as before:

```make
RASM := python3 rasm/rasm.py
DAYS := $(sort $(basename $(wildcard day??.asm day??.rasm)))

%.gen.asm: %.rasm
	$(RASM) build $< -o $@

%: %.gen.asm
	nasm $(AFLAGS) $< -o $@.o
	gcc -g $@.o -o $@
```

`rasm/Makefile` builds the ported examples (`make`, `make run D=01`) and runs
the tests (`make test`, `make fuzz N=2000`, `make lint`).

---

## 11. Testing

What was built (`rasm/tests`, run with `make test`):

1. **Pass-through:** a plain NASM file comes out byte-identical.
2. **Golden tests:** exact output for the spec examples (§7.2, §7.3) and the
   §7.1 allocation. This works because output is deterministic.
3. **Execution tests:** days 01–04 ported to `.rasm` are assembled, linked and
   run on `inputs/dayNN_sample.txt`; the output must equal the known answers and
   the hand-written binaries (when built).
4. **Allocation validator:** after colouring, every proc is re-checked against
   its live sets (no two simultaneously live variables share a register, no
   variable sits in a register a call clobbers while it is live across that
   call, no variable in a reserved register). It runs on every compile and
   raises an internal error on failure.
5. **Lint on the output:** the generated code for every example and every
   fuzz program must pass `rasm lint`, an independent check of saves, stack
   alignment and reads of clobbered registers.
6. **Fuzzing:** random procs (arithmetic, 32-bit views, forward branches,
   counted loops, a stack buffer, calls to a C function and to a local proc
   with either save policy) are compiled and executed, and the result is
   compared with a Python interpreter of the source. 3,000 programs ran clean;
   about a quarter stop with the v1 "out of registers" error, as expected
   without spilling.
7. **ABI harness:** the fuzz programs are called through an asm shim that puts
   canaries in every callee-saved register and checks them, and `rsp`, after
   the call; the C callee aborts if the stack is misaligned at a call.
   Deliberately broken builds (a dropped save, ignored call clobbers) are
   caught by these checks.
8. **Parallel-move unit tests:** all permutations of the six argument
   registers and 3,000 random mixes of register, memory, address and
   immediate sources, checked by simulation.
9. **Feature tests:** result and argument widening, `preserves all`, pinned
   parameters, stack locals and call padding, raw `call f(...)` outside procs,
   early returns, `noreturn`, and every error message.

---

## 12. Milestones

| # | Milestone | Deliverable | Done when | Status |
|---|---|---|---|---|
| M0 | Parser + pass-through | `rasm build` copies `.asm` unchanged; `%line` emission | round-trip test passes on days 01–04; gdb shows `.rasm` lines | done |
| M1 | C calls | `extern C` signatures; `call f(args) -> dst` with physical registers, immediates, labels and memory operands; parallel moves; varargs; plt | days 01–04 rewritten to use `call f(...)` produce identical output | done |
| M2 | Procs with physical registers | `proc/endproc`, `return`, save-set calculation, frame layout, alignment, single epilogue, push-depth tracking, `preserves all` | ABI harness passes; day04's `solve_line` ported with no hand-written push/pop | done |
| M3 | Variables + allocation | `var`, views, types, liveness, interference, hints, colouring, header comments, `explain` | days 01–04 fully ported to variables; allocation checker is clean; outputs match | done |
| M4 | Diagnostics + lint + stack locals | all of §8, `rasm lint`, `stack` | lint reports the known issues in day01/day02; fuzz testing runs clean | done |
| M5 | Stretch | spilling, >6 args, interprocedural clobber sets, finer register reservation | see §13 | open |

Beyond the plan, v1 also lowers `call f(...)` in plain NASM outside procs
(argument moves, varargs and PLT only: there is no frame there, so alignment
stays the programmer's job).

---

## 13. Future extensions

- **Spilling:** give a variable a frame slot. Use `[rsp+k]` directly where
  x86 allows a memory operand, otherwise load and store through a reserved
  scratch register.
- **Call-site saves** as a cheaper alternative to spilling: keep a value in a
  caller-saved register and push/pop it around the few calls it crosses.
- **Precise interprocedural clobbers:** for calls between procs in the same
  file, use the callee's actual clobber set instead of the ABI worst case, so
  that more variables can stay in caller-saved registers.
- **Finer reservation:** reserve a physical register only over the range
  where it is explicitly live, not the whole proc.
- **Red zone:** leaf procs could put stack locals in the 128-byte red zone
  with no `sub rsp`.
- **Floats:** `f32/f64` in signatures, XMM argument registers, a non-zero `al`
  for varargs, and `xvar` for XMM allocation.
- **Linux syscalls:** `syscall write(1, buf, n)` with the syscall convention
  (`rax` = number, `rdi rsi rdx r10 r8 r9`, clobbers `rcx r11`).
- **Win64 backend:** a different ABI table (`rcx rdx r8 r9`, shadow space,
  different callee-saved set).

---

## 14. Decisions

All six were taken as recommended:

1. **Local-proc convention.** Recommended: SysV by default, with `@reg` pins
   and `preserves all` as opt-ins. The alternative of defaulting to
   `preserves all`, closer to day04's style, makes callers simpler but every
   proc more expensive.
2. **Physical registers in procs** reserve the register for the whole proc (§5.7).
   Simple and predictable; it can be refined later without breaking source
   compatibility.
3. **Running out of registers** is an error in v1 rather than a spill.
   This keeps v1 small and the output free of surprises.
4. **View syntax** is `x.b/.w/.d/.q`. NASM allows dots in identifiers,
   but a collision with a real label inside a proc is unlikely, and it is detected.
5. **Implementation language:** Python 3.11+, standard library only.
6. **Repository location:** `rasm/` in this repo, to be split into its own
   repo once it is useful beyond Advent of Code.

---

## 15. Prior art

- 32-bit MASM's `PROC … USES` / `INVOKE` and NASMX's proc/invoke macros
  cover parts of jobs 1 and 2 with macros, but none of them allocate registers.
- HLA (High Level Assembly) goes much further towards a high-level language.
  `rasm` deliberately stays at the instruction level.
- Register allocation itself is the textbook graph-colouring problem. The
  greedy, hint-biased approach here (§6.4.6) is a simplified Chaitin–Briggs
  allocator without spilling, which is adequate for procs of this size.
