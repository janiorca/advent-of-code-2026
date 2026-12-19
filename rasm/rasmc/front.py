"""Module front end: splits a .rasm file into pass-through lines, extern C
signatures and procs, and collects the module-level symbol tables."""

import ast
import operator
import re
from dataclasses import dataclass, field

from . import abi, regs
from .diag import Reporter
from .lexer import (DATA_DIRECTIVES, IDENT_CHARS, IDENT_START, NAME_RE, Line, data_label,
                    parse_int, parse_line, split_operands)

EXIT_LABEL = ".rasm_exit"

NAME = rf"[{IDENT_START}][{IDENT_CHARS}]*"
PROC_RE = re.compile(
    rf"^(?:(export)\s+)?proc\s+({NAME})\s*\((.*)\)\s*(?:->\s*(\w+))?\s*"
    r"(?:preserves\s+(\w+))?\s*$")
EXTERN_C_RE = re.compile(rf"^extern\s+C\s+({NAME})\s*\((.*)\)\s*(?:->\s*(\w+))?\s*$")
CALLP_RE = re.compile(rf"^({NAME})\s*\((.*)\)\s*(?:->\s*(.+?))?\s*$")
FORBIDDEN_IN_PROC = {"section", "segment", "global", "extern", "default", "bits",
                     "common", "static", "cpu", "org", "proc", "export"}


@dataclass
class Param:
    name: str
    type: str
    pin: str | None = None


@dataclass
class Sig:
    name: str
    params: list[Param]
    ret: str
    varargs: bool
    kind: str                # "extern" | "proc" | "plain"
    preserves: str = "abi"   # "abi" | "all"
    line: int = 0

    @property
    def pinned(self):
        return any(p.pin for p in self.params)

    def arg_regs(self):
        """Register each fixed parameter arrives in."""
        out = []
        for i, p in enumerate(self.params):
            out.append(p.pin or (regs.ARG_REGS[i] if i < len(regs.ARG_REGS) else None))
        return out


@dataclass
class VarDecl:
    name: str
    type: str
    pin: str | None
    line: int
    is_param: bool = False


@dataclass
class StackDecl:
    name: str
    size: int
    align: int
    line: int


@dataclass
class BodyItem:
    kind: str     # comment | pre | label | asm | callp | return | decl
    line: Line
    label: str | None = None


@dataclass
class Proc:
    sig: Sig
    export: bool
    line: Line
    end_line: Line | None = None
    body: list[BodyItem] = field(default_factory=list)
    vars: dict = field(default_factory=dict)      # name -> VarDecl (params included)
    stacks: dict = field(default_factory=dict)    # name -> StackDecl
    labels: dict = field(default_factory=dict)    # local label -> line number


@dataclass
class Item:
    kind: str     # pass | extern_c | proc | callp
    line: Line | None = None
    proc: Proc | None = None


@dataclass
class Module:
    file: str
    lines: list[Line]
    items: list[Item] = field(default_factory=list)
    trailing_newline: bool = True
    sigs: dict = field(default_factory=dict)       # name -> Sig (extern C + procs)
    externs: set = field(default_factory=set)      # every extern name
    labels: set = field(default_factory=set)       # non-local labels defined here
    constants: dict = field(default_factory=dict)  # equ/%define/%assign -> int|None
    macros: set = field(default_factory=set)
    globals: set = field(default_factory=set)
    default_rel: bool = False
    has_gnu_stack: bool = False


# ------------------------------------------------------------------ helpers

_BINOPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.FloorDiv: operator.floordiv, ast.Div: operator.floordiv,
           ast.Mod: operator.mod, ast.LShift: operator.lshift, ast.RShift: operator.rshift,
           ast.BitAnd: operator.and_, ast.BitOr: operator.or_, ast.BitXor: operator.xor}


def eval_const(expr: str, consts: dict) -> int | None:
    """Evaluate a NASM constant expression made of literals and known constants."""
    v = parse_int(expr)
    if v is not None:
        return v
    py = re.sub(r"(?<![<>])/(?![/])", "//", expr)

    def lit(m):
        x = parse_int(m.group(0))
        return str(x) if x is not None else m.group(0)
    py = re.sub(r"\b[0-9][0-9A-Za-z_]*\b", lit, py)
    py = re.sub(r"'[^']*'|\"[^\"]*\"", lit, py)
    try:
        tree = ast.parse(py.strip(), mode="eval")
    except SyntaxError:
        return None

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, int):
            return n.value
        if isinstance(n, ast.Name):
            v = consts.get(n.id)
            if v is None:
                raise ValueError
            return v
        if isinstance(n, ast.BinOp) and type(n.op) in _BINOPS:
            return _BINOPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd, ast.Invert)):
            x = ev(n.operand)
            return -x if isinstance(n.op, ast.USub) else (~x if isinstance(n.op, ast.Invert) else x)
        raise ValueError
    try:
        return ev(tree)
    except (ValueError, ZeroDivisionError, TypeError):
        return None


def check_type(t, line, rep, allow_ret=False):
    if t in abi.TYPES or (allow_ret and t in abi.RET_ONLY):
        return t
    if t in abi.RESERVED_FLOAT:
        rep.error(line, f"type '{t}' is reserved for a later version (no floating point in v1)")
    rep.error(line, f"unknown type '{t}'",
              ["types: " + " ".join(abi.TYPES) + (" void noreturn" if allow_ret else "")])


def parse_decl(text, line, rep, what):
    """`name [: type] [@ reg]` -> (name, type, pin)."""
    m = re.fullmatch(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::\s*(\w+))?\s*(?:@\s*(\w+))?\s*", text)
    if not m:
        rep.error(line, f"malformed {what} '{text.strip()}'",
                  ["expected: name[: type] [@ register]"])
    name, t, pin = m.group(1), m.group(2) or abi.DEFAULT_TYPE, m.group(3)
    check_type(t, line, rep)
    if pin is not None:
        r = regs.lookup(pin)
        if r is None or r[1] != 64:
            rep.error(line, f"'{pin}' is not a 64-bit general purpose register")
        if r[0] == "rsp":
            rep.error(line, "rsp cannot hold a variable")
        pin = r[0]
    return name, t, pin


def check_name(name, line, rep, module, what):
    if not NAME_RE.match(name):
        rep.error(line, f"invalid {what} name '{name}'")
    low = name.lower()
    if regs.lookup(low) or low in regs.OPERAND_KEYWORDS:
        rep.error(line, f"{what} name '{name}' clashes with a register or NASM keyword")
    if name in module.labels or name in module.constants or name in module.externs \
            or name in module.sigs:
        rep.error(line, f"{what} '{name}' has the same name as a module-level symbol")


# --------------------------------------------------------------- the parser

def parse_signature_params(text, line, rep, kind):
    params, varargs = [], False
    parts = [p for p, _ in split_operands(text)] if text.strip() else []
    for i, p in enumerate(parts):
        if p == "...":
            if kind != "extern":
                rep.error(line, "'...' is only allowed in extern C signatures")
            if i != len(parts) - 1:
                rep.error(line, "'...' must be the last parameter")
            varargs = True
            continue
        if kind == "extern":
            m = re.fullmatch(r"(?:([A-Za-z_]\w*)\s*:\s*)?(\w+)", p)
            if not m:
                rep.error(line, f"malformed parameter type '{p}'")
            params.append(Param(m.group(1) or f"arg{i}", check_type(m.group(2), line, rep)))
        else:
            name, t, pin = parse_decl(p, line, rep, "parameter")
            params.append(Param(name, t, pin))
    if len(params) > len(regs.ARG_REGS) and not all(p.pin for p in params):
        rep.error(line, f"more than {len(regs.ARG_REGS)} integer parameters is not supported in v1")
    return params, varargs


def parse_module(text: str, file: str, rep: Reporter) -> Module:
    raw_lines = text.split("\n")
    trailing = text.endswith("\n")
    if trailing:
        raw_lines = raw_lines[:-1]
    lines = [parse_line(i + 1, l) for i, l in enumerate(raw_lines)]
    mod = Module(file=file, lines=lines, trailing_newline=trailing)

    # ---- pass 1: module-level symbols and signatures
    in_proc = False
    for ln in lines:
        code = ln.code
        mn = ln.mnemonic
        if ln.label and not ln.label.startswith(".") and not in_proc:
            mod.labels.add(ln.label)
        if mn is None:
            continue
        if mn in ("proc", "export"):
            m = PROC_RE.match(code)
            if not m:
                if mn == "proc" or code.startswith("export proc"):
                    rep.error(ln.num, "malformed proc header",
                              ["expected: [export] proc name(params) [-> type] [preserves all|abi]"])
            else:
                in_proc = True
                name = m.group(2)
                if name in mod.sigs:
                    rep.error(ln.num, f"'{name}' is already defined")
                params, _ = parse_signature_params(m.group(3), ln.num, rep, "proc")
                ret = check_type(m.group(4) or "void", ln.num, rep, allow_ret=True)
                pres = m.group(5) or "abi"
                if pres not in ("abi", "all"):
                    rep.error(ln.num, f"unknown save policy 'preserves {pres}' (use all or abi)")
                mod.sigs[name] = Sig(name, params, ret, False, "proc", pres, ln.num)
                mod.labels.add(name)
            continue
        if mn == "endproc":
            in_proc = False
            continue
        if mn == "extern":
            m = EXTERN_C_RE.match(code)
            if m:
                name = m.group(1)
                params, varargs = parse_signature_params(m.group(2), ln.num, rep, "extern")
                ret = check_type(m.group(3) or "void", ln.num, rep, allow_ret=True)
                mod.sigs[name] = Sig(name, params, ret, varargs, "extern", "abi", ln.num)
                mod.externs.add(name)
            elif code.split()[1:2] == ["C"]:
                rep.error(ln.num, "malformed extern C declaration",
                          ["expected: extern C name(type, ...) [-> type]"])
            else:
                for op, _ in ln.operands:
                    mod.externs.add(op.split(":")[0].strip())
            continue
        if mn == "global":
            for op, _ in ln.operands:
                mod.globals.add(op.split(":")[0].strip())
            continue
        if mn == "default" and ln.ops_text.lower() == "rel":
            mod.default_rel = True
        if mn in ("%define", "%assign", "%xdefine"):
            parts = ln.ops_text.split(None, 1)
            if parts and "(" not in parts[0]:
                mod.constants[parts[0]] = eval_const(parts[1], mod.constants) if len(parts) > 1 else None
            continue
        if mn in ("%macro", "%imacro"):
            parts = ln.ops_text.split()
            if parts:
                mod.macros.add(parts[0].lower())
            continue
        if mn == "section" and ".note.gnu-stack" in ln.ops_text.lower():
            mod.has_gnu_stack = True
        dl = data_label(ln)
        if dl and not in_proc:
            directive = ln.code.split()[1].lower()
            if directive == "equ":
                mod.constants[dl] = eval_const(ln.code.split(None, 2)[2], mod.constants)
            else:
                mod.labels.add(dl)

    # ---- pass 2: items
    i = 0
    while i < len(lines):
        ln = lines[i]
        mn = ln.mnemonic
        if mn in ("proc", "export") and PROC_RE.match(ln.code):
            proc, i = _parse_proc(lines, i, mod, rep)
            mod.items.append(Item("proc", ln, proc))
            continue
        if mn == "extern" and EXTERN_C_RE.match(ln.code):
            mod.items.append(Item("extern_c", ln))
        elif mn == "endproc":
            rep.error(ln.num, "'endproc' without a matching 'proc'")
        elif mn in ("var", "stack", "return"):
            rep.error(ln.num, f"'{mn}' is only allowed inside a proc")
        elif mn == "call" and CALLP_RE.match(ln.ops_text):
            mod.items.append(Item("callp", ln))
        else:
            mod.items.append(Item("pass", ln))
        i += 1
    return mod


def _parse_proc(lines, i, mod, rep):
    header = lines[i]
    m = PROC_RE.match(header.code)
    sig = mod.sigs[m.group(2)]
    proc = Proc(sig=sig, export=bool(m.group(1)), line=header)
    if header.label:
        rep.error(header.num, "a proc header cannot carry a label")
    for p in sig.params:
        check_name(p.name, header.num, rep, mod, "parameter")
        if p.name in proc.vars:
            rep.error(header.num, f"duplicate parameter '{p.name}'")
        proc.vars[p.name] = VarDecl(p.name, p.type, p.pin, header.num, is_param=True)
    if proc.export and sig.pinned:
        rep.warn(header.num, f"exported proc '{sig.name}' has pinned (non-ABI) parameters; "
                 "C callers will not pass them correctly")

    i += 1
    while i < len(lines):
        ln = lines[i]
        mn = ln.mnemonic
        if mn == "endproc":
            if ln.label:
                proc.body.append(BodyItem("label", ln, ln.label))
                _add_label(proc, ln, rep)
            proc.end_line = ln
            return proc, i + 1
        if ln.code.startswith("%") or (ln.label is None and ln.code.startswith("[")):
            proc.body.append(BodyItem("pre", ln))
            i += 1
            continue
        if ln.label is not None:
            _add_label(proc, ln, rep)
            proc.body.append(BodyItem("label", ln, ln.label))
        if mn is None:
            if ln.label is None:
                proc.body.append(BodyItem("comment", ln))
            i += 1
            continue
        if mn in FORBIDDEN_IN_PROC:
            if mn in ("proc", "export"):
                rep.error(ln.num, f"proc '{sig.name}' (line {header.num}) is missing 'endproc'")
            rep.error(ln.num, f"'{mn}' is not allowed inside a proc")
        if mn in DATA_DIRECTIVES or data_label(ln):
            rep.error(ln.num, "data definitions are not allowed inside a proc",
                      ["put data in a section outside the proc"])
        if mn == "var":
            for text, _ in split_operands(ln.ops_text):
                name, t, pin = parse_decl(text, ln.num, rep, "variable declaration")
                _declare(proc, mod, rep, ln.num, name)
                proc.vars[name] = VarDecl(name, t, pin, ln.num)
            proc.body.append(BodyItem("decl", ln))
        elif mn == "stack":
            mm = re.fullmatch(r"([A-Za-z_]\w*)\s*:\s*(.+?)(?:\s+align\s+(.+))?", ln.ops_text)
            if not mm:
                rep.error(ln.num, "malformed stack declaration", ["expected: stack name: size [align n]"])
            name = mm.group(1)
            size = eval_const(mm.group(2), mod.constants)
            align = eval_const(mm.group(3), mod.constants) if mm.group(3) else 8
            if size is None or size <= 0:
                rep.error(ln.num, f"stack size '{mm.group(2)}' must be a positive constant")
            if align is None or align <= 0 or align & (align - 1) or align > 4096:
                rep.error(ln.num, "stack alignment must be a power of two")
            _declare(proc, mod, rep, ln.num, name)
            proc.stacks[name] = StackDecl(name, size, align, ln.num)
            proc.body.append(BodyItem("decl", ln))
        elif mn == "return":
            proc.body.append(BodyItem("return", ln))
        elif mn == "call" and CALLP_RE.match(ln.ops_text):
            proc.body.append(BodyItem("callp", ln))
        else:
            proc.body.append(BodyItem("asm", ln))
        i += 1
    rep.error(header.num, f"proc '{sig.name}' is missing 'endproc'")


def _add_label(proc, ln, rep):
    name = ln.label
    if not name.startswith("."):
        rep.error(ln.num, f"non-local label '{name}' inside proc '{proc.sig.name}'",
                  ["use a local label (.name) or end the proc first"])
    if name == EXIT_LABEL:
        rep.error(ln.num, f"'{EXIT_LABEL}' is reserved for the generated epilogue")
    if name in proc.labels:
        rep.error(ln.num, f"label '{name}' already defined on line {proc.labels[name]}")
    proc.labels[name] = ln.num


def _declare(proc, mod, rep, line, name):
    check_name(name, line, rep, mod, "variable")
    if name in proc.vars or name in proc.stacks:
        prev = proc.vars.get(name) or proc.stacks.get(name)
        rep.error(line, f"'{name}' is already declared on line {prev.line}")
