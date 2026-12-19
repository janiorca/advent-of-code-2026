# rasm

A register-allocating front end for NASM (x86-64 Linux, System V ABI). You
write ordinary NASM instructions, but:

- **C calls** are one line: `call fgets(in_line, 256, fp) -> n` becomes the
  argument moves (in a safe order), `wrt ..plt`, `xor eax, eax` for varargs,
  stack alignment and the result move.
- **Procs save what they use:** `proc … endproc` gets exactly the push/pop it
  needs, a correctly aligned frame and a single epilogue.
- **Named variables instead of registers:** `var fp: ptr, n, max` are
  assigned to registers by liveness analysis. Values needed after a call go in
  callee-saved registers; short-lived ones use scratch registers that need no
  saving.

Anything else is plain NASM and passes through unchanged. The output is
readable NASM, and `%line` directives make gdb step through the `.rasm` source.
The full design is in [SPEC.md](SPEC.md).

## Example

```nasm
default rel
extern C fopen(ptr, ptr) -> ptr
extern C printf(ptr, ...) -> i32

section .rodata
mode: db "r", 0
fmt:  db "%ld", 10, 0

section .text
export proc main(argc: i32, argv: ptr) -> i32
    var fp: ptr, total
    call fopen([argv+8], mode) -> fp
    xor  total, total
    ...
    call printf(fmt, total)
    return 0
endproc
```

See `examples/` for days 01–04 of this repo ported to rasm.

## Usage

```sh
python3 rasm/rasm.py build day05.rasm -o day05.gen.asm   # compile to NASM
python3 rasm/rasm.py explain day05.rasm                  # which variable is in which register
python3 rasm/rasm.py lint day01.asm                      # ABI checks on plain NASM
```

From the repository root, `make day05` builds `day05.rasm` if there is no
`day05.asm` (via a generated, gitignored `day05.gen.asm`). Hand-written
`.asm` days build exactly as before.

Build options: `--no-line` (omit `%line`, for reading the output),
`--annotate` (comment generated lines with their source), `--no-pie`,
`--no-gdb-script` (see Debugging), `-W` (warnings are errors).

Inside `rasm/`:

```sh
make             # build examples/*.rasm into build/
make run D=02    # build and run on ../inputs/day02_sample.txt
make test        # pytest suite (needs nasm and gcc for the execution tests)
make fuzz N=2000 # longer random-program run
make lint        # lint the hand-written ../dayNN.asm
make grammar     # regenerate the editor syntax grammar
```

## Debugging

Binaries built from `.rasm` debug at the `.rasm` source: `%line` directives
point the line table at it, so breakpoints, stepping and backtraces show
`.rasm` lines.

rasm also embeds a small gdb script in the binary (a `.debug_gdb_scripts`
section) that knows which register holds which variable at every line.
gdb only runs embedded scripts from trusted places, so add this once to
`~/.gdbinit` (CLion's debugger reads it too):

```
add-auto-load-safe-path /path/to/advent-of-code-2026
```

Then, whenever the program is stopped in a `.rasm` file:

- **`$v_<name>`** holds each variable that is live at that line, with its
  declared type (`$v_total`, `$v_fp`, …). Variables that are not live are
  `void`. In CLion, add them in the **Watches** pane (`$v_total`); they
  update at every stop.
- **`rasm-vars`** (in gdb, or CLion's GDB console tab) lists them:

  ```
  (gdb) rasm-vars
    pos          rbx     ptr   0x555555558015
    total        r12     i64   6
    counts_p     r13     ptr   0x555555558414 <counts>
    nxt          r14     u8    121 'y'
    dist         rax     i64   2
  ```
- **`bt full`**, and MI clients that enable frame filters, show them as
  locals of the current frame.

Only live variables are listed: once a value is no longer needed, its
register may hold something else. Only the innermost frame is supported,
because rasm emits no unwind information. Stack locals show their address.
Build with `--no-gdb-script` to leave the section out.

## Editor support

`editors/rasm-syntax` is a syntax highlighting grammar for CLion (TextMate
Bundles) and VS Code. See [editors/README.md](editors/README.md) for setup.
`make grammar` regenerates it.

## Language summary

| Construct | Meaning |
|---|---|
| `extern C name(ptr, i32, ...) -> i64` | C signature (types: `i8 u8 i16 u16 i32 u32 i64 u64 ptr`, return also `void`/`noreturn`) |
| `[export] proc name(a: ptr, n) -> i64 [preserves all]` … `endproc` | function using the SysV convention; `export` adds `global` |
| `proc f(n @ rcx)` | parameter pinned to a register (custom convention) |
| `var x, p: ptr, c: u8, k @ rcx` | variables (default type `i64`); scope is the whole proc |
| `x.b` `x.w` `x.d` `x.q` | explicit 8/16/32/64-bit view of a variable |
| `stack buf: 256 [align 16]` | stack local; use as `[buf]`, `[buf+8]`, or `buf` as a call argument |
| `call f(x, 10, label, [mem], &[mem], buf) -> dst` | lowered call; a bare label passes its address |
| `return [value]` | set rax and leave through the epilogue (`ret` also works) |

Rules worth knowing:

- A register you name yourself inside a proc (including implicitly, as
  `rep stosb` does with rdi/rcx/rax) is reserved for that whole proc.
- Running out of registers is an error (no spilling in v1); the message lists
  what is live and why.
- Jumps must stay inside the proc. Use `.local` labels.

## Tests

`make test` runs the unit, golden, diagnostics and feature tests, the four
ported days against their known answers, and a fuzz test that compiles random
procs, runs them through a canary-checking harness (callee-saved registers,
`rsp`, stack alignment) and compares the results with a Python interpreter.
