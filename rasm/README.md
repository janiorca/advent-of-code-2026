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
`--no-dwarf` and `--gdb-script` (see Debugging), `-W` (warnings are errors).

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

rasm writes its own DWARF debug information (line table, functions,
variables with register locations, and call frame information), so a
debugger sees the `.rasm` program directly:

- breakpoints, stepping and backtraces use `.rasm` lines;
- **variables appear automatically**: CLion's Variables pane, gdb's
  `info locals` / `info args`, and expressions like `p total + dist` use the
  rasm variable names. A variable whose value is no longer needed shows as
  `<optimized out>`, because its register may already hold something else;
- backtraces are correct through rasm procs, and selecting a caller frame
  shows that frame's variables;
- stack locals show their contents (`stack buf: 24` prints as `{10, 20, 30}`).

Because the output carries its own debug info, **assemble it without
`-g`** (`nasm -f elf64 day05.gen.asm`). The makefiles do this. NASM's `-g`
would add a second, conflicting line table.

### Breakpoints in CLion

gdb accepts breakpoints in `.rasm` files (`break day05.rasm:42`), but CLion
only offers the gutter for file types it treats as debuggable source, and a
TextMate-highlighted `.rasm` file is not one of them. To click breakpoints in
the gutter, add `*.rasm` to CLion's assembly file type (Settings | Editor |
File Types, the type that `*.asm` belongs to). The trade-off is that CLion's
assembly highlighting replaces the rasm grammar in `editors/`. Note the CLion
issue [CPP-40092](https://youtrack.jetbrains.com/issue/CPP-40092): with the
CLion Nova engine, breakpoints in assembly files can be set but are ignored.

Without that association, use a symbolic breakpoint on a proc or label
(Run | View Breakpoints | + | Symbolic Breakpoint, e.g. `solve_line`), or type
`break day05.rasm:42` in the GDB console tab of the debug window.

### Options

- `--no-dwarf`: the older mode. rasm emits `%line` directives and you
  assemble with `nasm -g -F dwarf`. You get `.rasm` lines but no variables.
- `--gdb-script`: also embed a gdb script that sets `$v_<name>` convenience
  variables and adds a `rasm-vars` command. This is mainly useful with
  `--no-dwarf`. gdb runs embedded scripts only from trusted folders, so add
  `add-auto-load-safe-path /path/to/project` to `~/.gdbinit`.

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
