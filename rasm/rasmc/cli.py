"""Command line interface: rasm build | explain | lint."""

import argparse
import sys

from .compile import Options
from .diag import RasmError, Reporter
from .emit import compile_module, explain, render


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="rasm", description="register-allocating NASM front end")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="compile .rasm to NASM")
    b.add_argument("input")
    b.add_argument("-o", "--output", help="output file (default: stdout)")
    b.add_argument("--no-line", action="store_true", help="omit %%line directives")
    b.add_argument("--annotate", action="store_true", help="comment generated lines with their source")
    b.add_argument("--no-pie", action="store_true", help="no 'wrt ..plt' on extern calls")
    b.add_argument("--no-dwarf", action="store_true",
                   help="no rasm debug info; use %%line and assemble with nasm -g instead")
    b.add_argument("--gdb-script", action="store_true",
                   help="also embed a gdb script with $v_<name> variables and rasm-vars")
    b.add_argument("-W", "--werror", action="store_true", help="treat warnings as errors")

    e = sub.add_parser("explain", help="show register allocation per proc")
    e.add_argument("input")

    lt = sub.add_parser("lint", help="check plain NASM (or .rasm) for ABI mistakes")
    lt.add_argument("inputs", nargs="+")
    lt.add_argument("--no-pie", action="store_true")

    args = ap.parse_args(argv)

    if args.cmd == "lint":
        from .lint import lint_file
        status = 0
        for path in args.inputs:
            rep = Reporter(path)
            try:
                lint_file(open(path).read(), path, rep, pie=not args.no_pie)
            except RasmError as err:
                rep.diags.append(err.diag)
                status = 1
            rep.print(show_notes=True)
            if rep.warnings():
                status = max(status, 1)
        return status

    rep = Reporter(args.input)
    try:
        text = open(args.input).read()
    except OSError as err:
        print(f"rasm: {err}", file=sys.stderr)
        return 2
    opts = Options(pie=not getattr(args, "no_pie", False),
                   line_directives=not getattr(args, "no_line", False),
                   annotate=getattr(args, "annotate", False),
                   dwarf=not getattr(args, "no_dwarf", False),
                   gdb_script=getattr(args, "gdb_script", False))
    try:
        lines, results = compile_module(text, args.input, opts, rep)
    except RasmError as err:
        rep.print()
        print(err.diag.format(sys.stderr.isatty()), file=sys.stderr)
        return 1
    rep.print()
    if args.cmd == "explain":
        sys.stdout.write(explain(results))
        return 0
    if args.werror and rep.warnings():
        return 1
    out = render(lines, args.input, opts.line_directives)
    if args.output:
        with open(args.output, "w") as f:
            f.write(out)
    else:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
