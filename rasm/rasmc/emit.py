"""Whole-module compilation and output rendering."""

from .compile import Options, ProcCompiler, ProcResult, lower_raw_call
from .diag import Reporter
from .front import parse_module

GNU_STACK = "section .note.GNU-stack noalloc noexec nowrite progbits"


def compile_module(text: str, file: str, opts: Options, rep: Reporter):
    """Returns (output lines [(text, src_line)], [ProcResult])."""
    mod = parse_module(text, file, rep)
    out = []
    results: list[ProcResult] = []
    for item in mod.items:
        ln = item.line
        if item.kind == "pass":
            out.append((ln.raw, ln.num))
        elif item.kind == "extern_c":
            name = ln.code.split("(")[0].split()[-1]
            indent = ln.raw[:ln.code_col]
            out.append((f"{indent}extern {name}" + (f"    {ln.comment}" if ln.comment else ""), ln.num))
        elif item.kind == "callp":
            out += lower_raw_call(ln, mod, rep, opts)
        elif item.kind == "proc":
            res = ProcCompiler(item.proc, mod, rep, opts).compile()
            results.append(res)
            out += res.lines
    if opts.gdb_script and any(r.debug for r in results):
        from .gdbscript import section_lines
        out += [(text, None) for text in section_lines(results, file)]
    if opts.dwarf and results:
        from .dwarf import add_debug_info
        out = add_debug_info(out, results, file)
    else:
        out = [(t, s) for t, s in out if isinstance(t, str)]
    if not mod.has_gnu_stack:
        out.append(("", None))
        out.append((GNU_STACK, None))
    return out, results


def render(lines, file: str, line_directives: bool) -> str:
    if not line_directives:
        return "\n".join(t for t, _ in lines) + "\n"
    res = []
    cur, inc = None, 1
    for k, (text, src) in enumerate(lines):
        if src is not None and cur != src:
            nxt = next((s for _, s in lines[k + 1:k + 2]), None)
            inc = 1 if nxt == src + 1 else 0
            res.append(f"%line {src - inc}+{inc} {file}")
            cur = src
        res.append(text)
        if cur is not None:
            cur += inc
    return "\n".join(res) + "\n"


def explain(results: list[ProcResult]) -> str:
    out = []
    for r in results:
        out.append(f"proc {r.name}")
        if r.vars:
            w = max(len(v) for v in r.vars)
            for v in r.vars:
                tags = []
                if v in r.params:
                    tags.append("param")
                if v in r.across:
                    tags.append("live across a call")
                out.append(f"  {v:<{w}}  {r.colors[v]:<4} {', '.join(tags)}")
        else:
            out.append("  (no variables)")
        if r.reserved:
            res = ", ".join(f"{c} (line {ln}, {why})" for c, (ln, why, _) in sorted(r.reserved.items()))
            out.append(f"  reserved: {res}")
        out.append(f"  saves: {' '.join(r.saves) or '-'}   frame: {r.frame} bytes")
        for name, off in r.layout.items():
            out.append(f"  stack {name}: [rsp+{off}]")
        out.append("")
    return "\n".join(out)
