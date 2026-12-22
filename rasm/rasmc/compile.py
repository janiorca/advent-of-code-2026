"""Per-proc compilation: IR, CFG, liveness, register allocation, frame layout,
call/return lowering and emission."""

from collections import Counter
from dataclasses import dataclass, field

from . import abi, regs
from .analysis import (Eff, Opnd, OperandError, P, Scope, V, analyze_operand, asm_effects)
from .diag import Reporter
from .front import CALLP_RE, EXIT_LABEL, Module, Param, Proc, Sig
from .lexer import Line, split_operands
from .pmove import Move, MoveError, schedule


@dataclass(frozen=True)
class Mark:
    """A zero-size point in the output that the DWARF writer needs an address
    for: proc boundaries and every change of the CFA (stack pointer) rule."""
    kind: str            # proc_begin | proc_end | cfa | save | restore
    proc: str = ""
    cfa: int = 0         # CFA - rsp after this point
    reg: str = ""


CFA_PAD = "\0cfa+8"      # sentinels in lowered call text: rsp moved by 8
CFA_UNPAD = "\0cfa-8"


@dataclass
class Options:
    pie: bool = True
    line_directives: bool = True
    annotate: bool = False
    dwarf: bool = True          # emit rasm's own DWARF (assemble without -g)
    gdb_script: bool = False    # embed the variable/register map as a gdb script


# ------------------------------------------------------------------- calls

@dataclass
class Arg:
    text: str
    kind: str          # var | reg | imm | label | stack | load | addr
    opnd: Opnd | None
    ptype: str
    reg: str           # destination argument register


@dataclass
class CallInfo:
    target: str
    sig: Sig
    args: list
    dst: Opnd | None
    plt: bool
    clobbers: set


def callee_clobbers(sig: Sig | None) -> set:
    """Registers a call to `sig` may destroy (as seen by the caller)."""
    if sig is not None and sig.kind == "proc" and sig.preserves == "all":
        c = {r for r in sig.arg_regs() if r}
        if sig.ret not in ("void", "noreturn"):
            c.add("rax")
        return c
    return set(regs.CALLER_SAVED)


def resolve_target(target, nargs, mod: Module, rep: Reporter, line, local_labels=()):
    sig = mod.sigs.get(target)
    if sig is not None:
        return sig
    params = [Param(f"a{i}", "i64") for i in range(nargs)]
    if target in mod.externs:
        rep.warn(line, f"extern '{target}' has no signature; arguments are passed as i64",
                 [f"declare it with: extern C {target}(...) -> type"], once_key=("nosig", target))
        return Sig(target, params, "i64", False, "plain")
    if target not in mod.labels and target not in local_labels:
        rep.warn(line, f"call target '{target}' is not declared in this file",
                 once_key=("unknown", target))
    return Sig(target, params, "i64", False, "raw")


def parse_call(line: Line, scope: Scope, mod: Module, rep: Reporter, local_labels=()):
    m = CALLP_RE.match(line.ops_text)
    target, argtext, dsttext = m.group(1), m.group(2), m.group(3)
    base = line.ops_col + line.ops_text.index("(") + 1
    argparts = split_operands(argtext, base) if argtext.strip() else []
    sig = resolve_target(target, len(argparts), mod, rep, line.num, local_labels)
    fixed = len(sig.params)
    n = len(argparts)
    if sig.varargs:
        if n < fixed:
            rep.error(line.num, f"'{target}' takes at least {fixed} argument(s), {n} given")
    elif n != fixed:
        rep.error(line.num, f"'{target}' takes {fixed} argument(s), {n} given")
    arg_regs = sig.arg_regs() + regs.ARG_REGS[fixed:]
    if n > len(arg_regs) or any(r is None for r in arg_regs[:n]):
        rep.error(line.num, "more than 6 integer arguments is not supported in v1")
    labels = scope.labels | set(local_labels)
    args = []
    for k, (text, col) in enumerate(argparts):
        ptype = sig.params[k].type if k < fixed else "i64"
        try:
            if text.startswith("&"):
                inner = text[1:].strip()
                op = analyze_operand(inner, col + len(text) - len(inner), scope)
                if op.kind != "mem":
                    rep.error(line.num, f"'&' needs a memory operand, got '{inner}'")
                kind = "addr"
            else:
                op = analyze_operand(text, col, scope)
                kind = {"var": "var", "reg": "reg", "mem": "load", "stack": "stack"}.get(op.kind)
                if kind is None:
                    idents = [t for t in op.toks if t.kind == "ident"]
                    plain = len(idents) == 1 and all(t.kind in ("ident", "ws") for t in op.toks)
                    if plain and idents[0].text in labels:
                        kind = "label"
                    else:
                        kind = "imm"
                        if plain and idents[0].text not in mod.constants:
                            rep.warn(line.num, f"argument '{text}' is not a known label or "
                                     "constant; passed as an immediate value")
        except OperandError as e:
            rep.error(line.num, str(e))
        if op.kind == "reg" and op.high8:
            rep.error(line.num, f"high-byte register '{text}' cannot be passed as an argument")
        args.append(Arg(text, kind, op, ptype, arg_regs[k]))
    dst = None
    if dsttext:
        if sig.ret in ("void", "noreturn"):
            rep.error(line.num, f"'{target}' returns {sig.ret}; it has no result for '-> {dsttext}'")
        try:
            dst = analyze_operand(dsttext.strip(), line.ops_col + line.ops_text.rindex(dsttext), scope)
        except OperandError as e:
            rep.error(line.num, str(e))
        if dst.kind not in ("var", "reg", "mem"):
            rep.error(line.num, f"call result '-> {dsttext}' must be a variable, register or memory")
        if dst.kind == "reg" and dst.high8:
            rep.error(line.num, "a call result cannot go into a high-byte register")
    plt = target in mod.externs
    clobbers = callee_clobbers(sig) | {a.reg for a in args}
    if sig.varargs:
        clobbers.add("rax")
    return CallInfo(target, sig, args, dst, plt, clobbers)


def ext_op(src_width, dst_width, is_signed):
    """Instruction kind to widen a register value for a destination width."""
    if src_width >= dst_width or src_width == 64:
        return "mov"
    if src_width == 32:
        return "movsxd" if is_signed else "mov32"
    return "movsx" if is_signed else "movzx"


class Lowerer:
    """Turns calls and returns into instructions, given a register mapping."""

    def __init__(self, mod: Module, opts: Options, color, rewrite, var_type):
        self.mod, self.opts = mod, opts
        self.color = color          # var name -> canon
        self.rewrite = rewrite      # (Opnd, depth) -> text
        self.var_type = var_type    # var name -> type

    def label_ref(self, name):
        return f"[{name}]" if self.mod.default_rel or not self.opts.pie else f"[rel {name}]"

    def src_reg(self, op: Opnd):
        """(canon, width, signed) for a var or reg operand."""
        if op.kind == "var":
            return self.color[op.var], op.width, abi.signed(self.var_type(op.var))
        return op.canon, op.width, None

    def load_move(self, dst, op: Opnd, depth, ptype) -> Move:
        """Load a memory operand into dst, sized by the operand's size keyword or the
        parameter type, extending to the parameter width."""
        text = self.rewrite(op, depth)
        pw, ps = abi.width(ptype), abi.signed(ptype)
        size = op.width or pw
        reads = {self.color[n] if k == "v" else n for k, n in op.reads}
        if size == 64:
            return Move(dst, "load", text, op="mov", width=64, reads=reads)
        if size == 32 and not (pw == 64 and ps):
            return Move(dst, "load", text, op="mov", width=32, reads=reads)
        if op.width is None:
            text = f"{regs.KEYWORD_OF_SIZE[size]} {text}"
        if size == 32:
            return Move(dst, "load", text, op="movsxd", reads=reads)
        return Move(dst, "load", text, op="movsx" if ps else "movzx", reads=reads)

    def call(self, c: CallInfo, depth: int, align: bool, scratch: list[str]) -> list[str]:
        moves = []
        for a in c.args:
            pw, ps = abi.width(a.ptype), abi.signed(a.ptype)
            if a.kind in ("var", "reg"):
                r, sw, ss = self.src_reg(a.opnd)
                op = ext_op(sw, pw, ps if ss is None else ss)
                moves.append(Move(a.reg, "reg", r, op=op, src_width=sw))
            elif a.kind == "load":
                moves.append(self.load_move(a.reg, a.opnd, depth, a.ptype))
            elif a.kind == "addr":
                text = self.rewrite(a.opnd, depth)
                reads = {self.color[n] if k == "v" else n for k, n in a.opnd.reads}
                moves.append(Move(a.reg, "lea", text, reads=reads))
            elif a.kind == "stack":
                text = self.rewrite(a.opnd, depth)    # becomes [rsp+k]
                moves.append(Move(a.reg, "lea", text, reads=set()))
            elif a.kind == "label":
                moves.append(Move(a.reg, "lea", self.label_ref(a.text.strip())))
            else:
                moves.append(Move(a.reg, "imm", a.text.strip(), width=32 if pw <= 32 else 64))
        out = schedule(moves, scratch)
        if c.sig.varargs:
            out.append("xor eax, eax")
        if align:
            out += ["sub rsp, 8", CFA_PAD]
        out.append(f"call {c.target}" + (" wrt ..plt" if c.plt and self.opts.pie else ""))
        if align:
            out += ["add rsp, 8", CFA_UNPAD]
        if c.dst is not None:
            out += self.result(c, depth)
        return out

    def result(self, c: CallInfo, depth) -> list[str]:
        rt = c.sig.ret
        rw, rs = abi.width(rt), abi.signed(rt)
        d = c.dst
        if d.kind == "mem":
            return [f"mov {self.rewrite(d, depth)}, {regs.view('rax', rw)}"]
        dr, dw, _ = self.src_reg(d)
        return widen("rax", rw, rs, dr, dw)

    def ret_value(self, op: Opnd, rt: str, depth) -> list[str]:
        rw, rs = abi.width(rt), abi.signed(rt)
        if op.kind in ("var", "reg"):
            r, sw, ss = self.src_reg(op)
            return widen(r, sw, rs if ss is None else ss, "rax", max(rw, 32))
        if op.kind == "mem":
            return [self.load_move("rax", op, depth, rt).render()]
        if op.kind == "stack":
            return [f"lea rax, {self.rewrite(op, depth)}"]
        idents = [t for t in op.toks if t.kind == "ident"]
        if len(idents) == 1 and all(t.kind in ("ident", "ws") for t in op.toks) \
                and idents[0].text in (self.mod.labels | self.mod.externs):
            return [f"lea rax, {self.label_ref(idents[0].text)}"]
        return [Move("rax", "imm", op.text, width=32 if rw <= 32 else 64).render()]


def widen(src, sw, is_signed, dst, dw) -> list[str]:
    """Copy register src (width sw) into dst at width dw, extending if needed."""
    if sw >= dw:
        if src == dst:
            return []
        return [f"mov {regs.view(dst, dw)}, {regs.view(src, dw)}"]
    if sw == 32:
        if is_signed and dw == 64:
            return [f"movsxd {regs.view(dst, 64)}, {regs.view(src, 32)}"]
        return [f"mov {regs.view(dst, 32)}, {regs.view(src, 32)}"]
    # 8/16 -> wider
    if is_signed:
        return [f"movsx {regs.view(dst, 64 if dw == 64 else 32)}, {regs.view(src, sw)}"]
    return [f"movzx {regs.view(dst, 32)}, {regs.view(src, sw)}"]


# -------------------------------------------------------------------- IR

@dataclass
class Ins:
    op: str                      # entry | comment | label | asm | call | ret | end
    src: int
    line: Line | None = None
    label: str | None = None
    eff: Eff = field(default_factory=Eff)
    call: CallInfo | None = None
    ret_op: Opnd | None = None
    implicit: bool = False       # 'ret' that came from a plain `ret`
    is_call: bool = False
    plain_plt: bool = False
    succ: list = field(default_factory=list)


@dataclass
class ProcResult:
    name: str
    lines: list                   # [(text, src)]
    colors: dict
    saves: list
    frame: int
    layout: dict
    reserved: dict
    across: set
    params: list
    vars: list
    debug: dict = field(default_factory=dict)   # source line -> [(var, reg, type)] live there
    depths: dict = field(default_factory=dict)  # source line -> bytes pushed in the body
    types: dict = field(default_factory=dict)   # var -> type
    cfa_base: int = 8                           # CFA - rsp in the body (depth 0)
    export: bool = False
    line: int = 0                               # header line
    stack_sizes: dict = field(default_factory=dict)


class ProcCompiler:
    def __init__(self, proc: Proc, mod: Module, rep: Reporter, opts: Options):
        self.p, self.mod, self.rep, self.opts = proc, mod, rep, opts
        self.sig = proc.sig
        self.scope = Scope(vars=proc.vars, stacks=proc.stacks,
                           labels=mod.labels | mod.externs | set(mod.sigs),
                           constants=mod.constants)
        self.ins: list[Ins] = []

    # ---------------------------------------------------------------- build
    def compile(self) -> ProcResult:
        from .lint import check_reads_after_call, check_rip_index
        self.build()
        self.cfg()
        check_reads_after_call(self.ins, self.rep, lambda ins: ins.eff.clobbers)
        if self.mod.default_rel or self.opts.pie:
            for ins in self.ins:
                if ins.op == "asm":
                    check_rip_index(ins.line, ins.eff, self.rep)
        self.liveness()
        self.stack_depths()
        self.collect_reserved()
        self.build_graph()
        self.color_vars()
        self.validate()
        self.frame()
        return self.emit()

    def var_type(self, name):
        return self.p.vars[name].type

    def build(self):
        p = self.p
        entry = Ins("entry", p.line.num, p.line)
        entry.eff.defs = {V(x.name) for x in self.sig.params}
        self.ins.append(entry)
        for item in p.body:
            ln = item.line
            if item.kind in ("comment", "pre", "decl"):
                ins = Ins("comment", ln.num, ln, label=item.kind)
                self.ins.append(ins)
            elif item.kind == "label":
                self.ins.append(Ins("label", ln.num, ln, label=item.label))
            elif item.kind == "asm":
                self.build_asm(ln)
            elif item.kind == "callp":
                self.build_call(ln)
            elif item.kind == "return":
                self.build_return(ln)
        self.ins.append(Ins("end", p.end_line.num, p.end_line))

    def build_asm(self, ln: Line):
        mn = ln.mnemonic
        if mn in ("ret", "retn"):
            if ln.operands:
                self.rep.error(ln.num, f"'{mn} n' is not supported inside a proc")
            self.ins.append(Ins("ret", ln.num, ln, implicit=True))
            return
        if mn in ("leave", "enter"):
            self.rep.error(ln.num, f"'{mn}' is not supported inside a proc (rasm manages the frame)")
        try:
            eff = asm_effects(ln, self.scope, self.mod.constants)
        except OperandError as e:
            self.rep.error(ln.num, str(e))
        for op in eff.ops:
            if op.kind == "stack":
                self.rep.error(ln.num, f"stack local '{op.text}' must be used inside [ ]",
                               [f"e.g. lea rdi, [{op.text}]"])
        if mn.split()[-1] in self.mod.macros:
            if any(op.kind == "var" or any(r[0] == "v" for r in op.reads) for op in eff.ops):
                self.rep.error(ln.num, f"variables cannot be passed to the macro '{mn}'",
                               ["macros are opaque to rasm; use registers here"])
            self.rep.warn(ln.num, f"macro '{mn}' is analysed conservatively",
                          once_key=("macro", mn))
        elif eff.unknown:
            self.rep.warn(ln.num, f"unknown instruction '{mn}' analysed conservatively "
                          "(first operand read+write, caller-saved registers clobbered)",
                          once_key=("unknown", mn))
        ins = Ins("asm", ln.num, ln, eff=eff)
        if eff.kind in ("jmp", "jcc"):
            if eff.indirect:
                self.rep.error(ln.num, "indirect jumps are not supported inside a proc")
            if eff.target not in self.p.labels:
                self.rep.error(ln.num, f"jump target '{eff.target}' is not a label in proc "
                               f"'{self.sig.name}'", ["jumps out of a proc would skip its epilogue"])
        if eff.kind == "call":
            ins.is_call = True
            sig = self.mod.sigs.get(eff.target) if not eff.indirect else None
            eff.clobbers |= callee_clobbers(sig)
            if sig is not None and sig.ret == "noreturn":
                eff.kind = "noreturn"
            if eff.target in self.mod.externs and self.opts.pie and "wrt" not in ln.ops_text.lower():
                ins.plain_plt = True
        self.ins.append(ins)

    def build_call(self, ln: Line):
        c = parse_call(ln, self.scope, self.mod, self.rep, self.p.labels)
        eff = Eff()
        for a in c.args:
            op = a.opnd
            if a.kind == "var":
                eff.uses.add(V(op.var))
            elif a.kind == "reg":
                eff.uses.add(P(op.canon))
                eff.named.setdefault(op.canon, "explicit")
            elif a.kind in ("load", "addr"):
                eff.uses |= op.reads
                for k, n in op.reads:
                    if k == "p":
                        eff.named.setdefault(n, "explicit")
        d = c.dst
        if d is not None:
            if d.kind == "var":
                eff.defs.add(V(d.var))
                if d.explicit and d.width < 32 and d.width < abi.width(self.var_type(d.var)):
                    eff.uses.add(V(d.var))
            elif d.kind == "reg":
                eff.defs.add(P(d.canon))
                eff.named.setdefault(d.canon, "explicit")
            else:
                eff.uses |= d.reads
                for k, n in d.reads:
                    if k == "p":
                        eff.named.setdefault(n, "explicit")
        eff.named.pop("rsp", None)
        eff.kind = "noreturn" if c.sig.ret == "noreturn" else "normal"
        eff.clobbers = set(c.clobbers)
        eff.target = c.target
        self.ins.append(Ins("call", ln.num, ln, eff=eff, call=c, is_call=True))

    def build_return(self, ln: Line):
        ins = Ins("ret", ln.num, ln)
        if ln.ops_text:
            if len(ln.operands) != 1:
                self.rep.error(ln.num, "return takes a single operand")
            if self.sig.ret in ("void", "noreturn"):
                self.rep.error(ln.num, f"proc '{self.sig.name}' returns {self.sig.ret}; "
                               "'return' cannot carry a value")
            text, col = ln.operands[0]
            try:
                op = analyze_operand(text, col, self.scope)
            except OperandError as e:
                self.rep.error(ln.num, str(e))
            if op.kind == "reg" and op.high8:
                self.rep.error(ln.num, "cannot return a high-byte register")
            ins.ret_op = op
            if op.kind == "var":
                ins.eff.uses.add(V(op.var))
            elif op.kind == "reg":
                ins.eff.uses.add(P(op.canon))
                ins.eff.named.setdefault(op.canon, "explicit")
            elif op.kind == "mem":
                ins.eff.uses |= op.reads
                for k, n in op.reads:
                    if k == "p":
                        ins.eff.named.setdefault(n, "explicit")
            ins.eff.named.pop("rsp", None)
        elif self.sig.ret not in ("void", "noreturn"):
            self.rep.warn(ln.num, f"'return' without a value in proc '{self.sig.name}' "
                          f"returning {self.sig.ret}")
        self.ins.append(ins)

    # ------------------------------------------------------------ analysis
    def cfg(self):
        idx = {ins.label: i for i, ins in enumerate(self.ins) if ins.op == "label"}
        for i, ins in enumerate(self.ins):
            k = ins.eff.kind
            if ins.op in ("ret", "end"):
                ins.succ = []
            elif ins.op in ("asm", "call") and k == "noreturn":
                ins.succ = []
            elif ins.op == "asm" and k == "jmp":
                ins.succ = [idx[ins.eff.target]]
            elif ins.op == "asm" and k == "jcc":
                ins.succ = [i + 1, idx[ins.eff.target]]
            else:
                ins.succ = [i + 1]
        seen = {0}
        work = [0]
        while work:
            i = work.pop()
            for s in self.ins[i].succ:
                if s not in seen:
                    seen.add(s)
                    work.append(s)
        self.reachable = seen

    def liveness(self):
        n = len(self.ins)
        self.use = [{x for k, x in ins.eff.uses if k == "v"} for ins in self.ins]
        self.defs = [{x for k, x in ins.eff.defs if k == "v"} for ins in self.ins]
        live_in = [set() for _ in range(n)]
        live_out = [set() for _ in range(n)]
        changed = True
        while changed:
            changed = False
            for i in range(n - 1, -1, -1):
                out = set()
                for s in self.ins[i].succ:
                    out |= live_in[s]
                inn = self.use[i] | (out - self.defs[i])
                if out != live_out[i] or inn != live_in[i]:
                    live_out[i], live_in[i] = out, inn
                    changed = True
        self.live_in, self.live_out = live_in, live_out

        params = {x.name for x in self.sig.params}
        self.params_live = [x.name for x in self.sig.params if x.name in live_out[0]]
        uninit = live_in[0]
        for v in sorted(uninit, key=lambda v: self.p.vars[v].line):
            first = next((self.ins[i].src for i in range(len(self.ins)) if v in self.use[i]),
                         self.p.vars[v].line)
            self.rep.warn(first, f"variable '{v}' may be read before it is written")
        self.defs[0] = set(self.params_live) | uninit
        self.ins[0].eff.defs = {V(x) for x in self.defs[0]}
        live_in[0] = set()
        self.referenced = set()
        for i, ins in enumerate(self.ins[1:], 1):
            self.referenced |= self.use[i] | self.defs[i]
        self.nodes = self.referenced | set(self.params_live) | uninit
        self.params = params
        used = set().union(*self.use)
        for v, decl in self.p.vars.items():
            if decl.is_param:
                continue
            if v not in self.referenced:
                self.rep.note(decl.line, f"variable '{v}' is declared but never used")
            elif v not in used:
                self.rep.note(decl.line, f"variable '{v}' is written but never read")

        end = len(self.ins) - 1
        if end in self.reachable and self.sig.ret not in ("void", "noreturn"):
            self.rep.warn(self.ins[end].src, f"proc '{self.sig.name}' can reach 'endproc' "
                          f"without returning a value")
        if end in self.reachable and self.sig.ret == "noreturn":
            self.rep.warn(self.ins[end].src, f"noreturn proc '{self.sig.name}' can reach 'endproc'")

    def stack_depths(self):
        n = len(self.ins)
        depth = [None] * n
        depth[0] = 0
        work = [0]
        while work:
            i = work.pop()
            ins = self.ins[i]
            d = depth[i]
            delta = ins.eff.stack_delta if ins.op == "asm" else 0
            if delta is None:
                self.rep.error(ins.src, "rsp is modified in a way rasm cannot track",
                               ["only push/pop and add/sub rsp, constant are allowed in a proc"])
            for s in ins.succ:
                nd = d + delta
                if depth[s] is None:
                    depth[s] = nd
                    work.append(s)
                elif depth[s] != nd:
                    self.rep.error(self.ins[s].src, f"stack depth differs where paths join "
                                   f"({depth[s]} vs {nd} bytes pushed)")
        for ins, d in zip(self.ins, depth):
            if ins.op in ("ret", "end") and d not in (None, 0):
                self.rep.error(ins.src, f"stack is not balanced at return ({d} bytes still pushed)")
        self.depth = [d if d is not None else 0 for d in depth]

    def collect_reserved(self):
        self.reserved = {}
        for ins in self.ins:
            for canon, why in ins.eff.named.items():
                if canon not in self.reserved:
                    self.reserved[canon] = (ins.src, why, ins.line.code if ins.line else "")

    # ---------------------------------------------------------- allocation
    def build_graph(self):
        nodes = self.nodes
        self.adj = {v: set() for v in nodes}
        self.forbid = {v: {} for v in nodes}
        self.across = set()
        self.hints = {v: Counter() for v in nodes}
        self.partners = {v: set() for v in nodes}

        def edge(a, b):
            if a in self.adj and b in self.adj:
                self.adj[a].add(b)
                self.adj[b].add(a)

        for i, ins in enumerate(self.ins):
            lo, ds = self.live_out[i], self.defs[i]
            for d in ds:
                for v in lo:
                    if v != d and ins.eff.copy != (d, v):
                        edge(d, v)
            live_defs = sorted(ds & lo)
            for a in live_defs:
                for b in live_defs:
                    if a != b:
                        edge(a, b)
            if ins.eff.clobbers:
                for v in lo - ds:
                    for r in ins.eff.clobbers:
                        self.forbid[v].setdefault(r, ins.src)
                    if ins.is_call:
                        self.across.add(v)
            if ins.eff.copy:
                a, b = ins.eff.copy
                self.partners[a].add(b)
                self.partners[b].add(a)
            if ins.op == "call":
                across = lo - ds
                for a in ins.call.args:
                    if a.kind == "var" and a.opnd.var not in across:
                        self.hints[a.opnd.var][a.reg] += 2
                d = ins.call.dst
                if d is not None and d.kind == "var":
                    self.hints[d.var]["rax"] += 2
            if ins.op == "ret" and ins.ret_op is not None and ins.ret_op.kind == "var":
                self.hints[ins.ret_op.var]["rax"] += 2
        for p, r in zip(self.sig.params, self.sig.arg_regs()):
            if p.name in self.hints:
                self.hints[p.name][r] += 4

    def decl_index(self, v):
        return list(self.p.vars).index(v)

    def color_vars(self):
        self.color = {}
        pinned = {v: self.p.vars[v].pin for v in self.nodes if self.p.vars[v].pin}
        order = sorted(self.nodes, key=lambda v: (v not in pinned, v not in self.across,
                                                   -len(self.adj[v]), self.decl_index(v)))
        for v in order:
            taken = {self.color[u]: u for u in self.adj[v] if u in self.color}
            if v in pinned:
                r = pinned[v]
                if r in taken:
                    self.rep.error(self.p.vars[v].line, f"'{v}' and '{taken[r]}' are both pinned "
                                   f"to {r} but are live at the same time")
                if r in self.forbid[v]:
                    self.rep.error(self.forbid[v][r], f"'{v}' is pinned to {r}, which this call "
                                   "clobbers while the variable is still needed")
                self.color[v] = r
                continue
            cands = [r for r in regs.ALLOC_ORDER
                     if r not in self.reserved and r not in self.forbid[v] and r not in taken]
            if not cands:
                self.alloc_fail(v)
            weight = Counter(self.hints[v])
            for u in self.partners[v]:
                if u in self.color:
                    weight[self.color[u]] += 3
            for u in self.adj[v]:            # leave neighbours' preferred registers free
                if u not in self.color:
                    for r in self.hints[u]:
                        weight[r] -= 1
            self.color[v] = max(cands, key=lambda r: (weight.get(r, 0), -cands.index(r)))

    def alloc_fail(self, v):
        best = max((i for i in range(len(self.ins)) if v in self.live_out[i] or v in self.defs[i]),
                   key=lambda i: len(self.live_out[i] | self.defs[i]))
        live = sorted(self.live_out[best] | self.defs[best], key=self.decl_index)
        across = [x for x in live if x in self.across]
        avail = [r for r in regs.ALLOC_ORDER if r not in self.reserved]
        avail_callee = [r for r in avail if r in regs.CALLEE_SAVED]
        notes = [f"live: {', '.join(live)}"]
        if across:
            notes.append(f"{len(across)} of them live across calls ({', '.join(across)}); "
                         f"{len(avail_callee)} callee-saved registers available")
        if self.reserved:
            res = ", ".join(f"{r} (line {ln})" for r, (ln, _, _) in sorted(self.reserved.items()))
            notes.append(f"reserved by explicit register use: {res}")
        notes.append("hint: shorten a live range, keep a value in a 'stack' local, "
                     "or avoid naming registers directly in this proc")
        self.rep.error(self.ins[best].src, f"proc '{self.sig.name}' runs out of registers "
                       f"for '{v}' ({len(avail)} allocatable)", notes)

    def validate(self):
        """Independent re-check of the colouring against the live sets."""
        bad = []
        for i, ins in enumerate(self.ins):
            for d in self.defs[i]:
                for v in self.live_out[i]:
                    if v != d and ins.eff.copy != (d, v) and self.color[v] == self.color[d]:
                        bad.append(f"line {ins.src}: '{d}' and '{v}' share {self.color[d]}")
            for v in self.live_out[i] - self.defs[i]:
                if self.color[v] in ins.eff.clobbers:
                    bad.append(f"line {ins.src}: '{v}' in {self.color[v]} clobbered")
        for v, r in self.color.items():
            if r in self.reserved and not self.p.vars[v].pin:
                bad.append(f"'{v}' in reserved register {r}")
        if bad:
            raise AssertionError("rasm internal error: invalid allocation\n  " + "\n  ".join(bad))

    # --------------------------------------------------------------- frame
    def frame(self):
        written = set()
        for i, ins in enumerate(self.ins):
            written |= {x for k, x in ins.eff.defs if k == "p"}
            written |= ins.eff.clobbers
            if ins.op == "ret" and ins.ret_op is not None:
                written.add("rax")
        arrival = dict(zip([p.name for p in self.sig.params], self.sig.arg_regs()))
        for v, r in self.color.items():
            defined = any(v in self.defs[i] for i in range(1, len(self.ins)))
            if v in arrival and r == arrival[v] and not defined:
                continue
            written.add(r)
        written.discard("rsp")
        if self.sig.preserves == "all":
            keep = set(r for r in self.sig.arg_regs() if r)
            if self.sig.ret not in ("void", "noreturn"):
                keep.add("rax")
            saves = written - keep
        else:
            saves = written & set(regs.CALLEE_SAVED)
        self.saves = [r for r in regs.SAVE_ORDER if r in saves]

        off = 0
        self.layout = {}
        for s in sorted(self.p.stacks.values(), key=lambda s: (-s.align, s.line)):
            if s.align > 16:
                self.rep.error(s.line, "stack locals aligned above 16 bytes are not supported")
            off = (off + s.align - 1) // s.align * s.align
            self.layout[s.name] = off
            off += s.size
        size = (off + 7) // 8 * 8
        self.has_calls = any(ins.is_call for ins in self.ins)
        needs16 = self.has_calls or any(s.align == 16 for s in self.p.stacks.values())
        base = 8 + 8 * len(self.saves)
        if needs16:
            size += (16 - (base + size) % 16) % 16
        self.frame_size = size
        self.epilogue_empty = not self.saves and size == 0

    # ---------------------------------------------------------------- emit
    def rewrite(self, op: Opnd, depth: int) -> str:
        out = []
        for t in op.toks:
            if t.kind == "ident":
                vr = self.scope.var_ref(t.text)
                if vr:
                    name, w, explicit = vr
                    if t.depth > 0 and not explicit:
                        w = 64
                    out.append(regs.view(self.color[name], w))
                    continue
                if t.text in self.p.stacks:
                    k = self.layout[t.text] + depth
                    text = f"rsp+{k}" if k else "rsp"
                    out.append(text if t.depth > 0 else f"[{text}]")
                    continue
            out.append(t.text)
        return "".join(out)

    def emit(self) -> ProcResult:
        p, sig = self.p, self.sig
        out = []
        hsrc = p.line.num

        def put(text, src, comment=""):
            out.append((f"    {text}" + (f"    {comment}" if comment else ""), src))

        names = [x.name for x in sig.params] + [v for v in p.vars if not p.vars[v].is_param]
        mapping = " ".join(f"{v}={regs.view(self.color[v], 64)}" for v in names if v in self.color)
        info = f"; rasm: {sig.name} | {mapping or '-'} | saves {' '.join(self.saves) or '-'}" \
               f" | frame {self.frame_size}"
        if p.export and sig.name not in self.mod.globals:
            out.append((f"global {sig.name}", hsrc))
        if p.line.comment:
            info += "  " + p.line.comment
        out.append((f"{sig.name}:    {info}", hsrc))
        out.append((Mark("proc_begin", sig.name), hsrc))
        cfa = 8
        for r in self.saves:
            put(f"push {r}", hsrc)
            cfa += 8
            out.append((Mark("save", sig.name, cfa, r), hsrc))
        if self.frame_size:
            put(f"sub rsp, {self.frame_size}", hsrc)
            cfa += self.frame_size
            out.append((Mark("cfa", sig.name, cfa), hsrc))
        base = cfa
        self.cur_cfa = cfa
        arrival = dict(zip([x.name for x in sig.params], sig.arg_regs()))
        moves = [Move(self.color[v], "reg", arrival[v]) for v in self.params_live]
        live0 = {self.color[v] for v in self.live_out[0]}
        scratch = [r for r in ["r11", "r10", "rax"] + regs.CALLER_SAVED if r not in live0]
        for text in schedule(moves, scratch):
            put(text, hsrc)

        low = Lowerer(self.mod, self.opts, self.color, self.rewrite, self.var_type)
        exit_used = False
        fall_ret = False
        last = len(self.ins) - 1
        for i, ins in enumerate(self.ins):
            if i == 0:
                continue
            ln = ins.line
            depth = self.depth[i]
            comment = ln.comment if ln else ""
            if ins.op not in ("comment", "end") and base + depth != self.cur_cfa:
                self.cur_cfa = base + depth
                out.append((Mark("cfa", sig.name, self.cur_cfa), ins.src))
            if ins.op == "comment":
                if ins.label == "decl":
                    if ln.comment:
                        out.append((" " * ln.code_col + ln.comment, ins.src))
                else:
                    out.append((ln.raw, ins.src))
            elif ins.op == "label":
                if ln.code or ln.mnemonic == "endproc":
                    out.append((f"{ins.label}:", ins.src))
                else:
                    out.append((ln.raw, ins.src))
            elif ins.op == "asm":
                text = self.emit_asm(ins, depth)
                if text is not None:
                    out.append((text, ins.src))
                elif comment:
                    out.append((" " * ln.code_col + comment, ins.src))
            elif ins.op == "call":
                align = self.depth[i] % 16 != 0
                live_across = {self.color[v] for v in self.live_out[i] - self.defs[i]}
                scratch = [r for r in ["r11", "r10", "rax"] + regs.CALLER_SAVED
                           if r in ins.call.clobbers and r not in live_across]
                try:
                    lines = low.call(ins.call, depth, align, scratch)
                except MoveError as e:
                    self.rep.error(ins.src, f"cannot arrange call arguments: {e}")
                self.put_group(out, lines, ins, put)
            elif ins.op == "ret":
                lines = []
                if ins.ret_op is not None:
                    lines = low.ret_value(ins.ret_op, sig.ret, depth)
                if self.epilogue_empty:
                    lines.append("ret")
                elif self.falls_through(i):
                    fall_ret = True
                else:
                    lines.append(f"jmp {EXIT_LABEL}")
                    exit_used = True
                if not lines and comment:
                    out.append((" " * ln.code_col + comment, ins.src))
                self.put_group(out, lines, ins, put)
            elif ins.op == "end":
                end_reachable = last in self.reachable
                if self.epilogue_empty:
                    if end_reachable:
                        put("ret", ins.src)
                else:
                    if exit_used:
                        out.append((f"{EXIT_LABEL}:", ins.src))
                    if exit_used or fall_ret or end_reachable:
                        if base != self.cur_cfa:
                            out.append((Mark("cfa", sig.name, base), ins.src))
                        cfa = base
                        if self.frame_size:
                            put(f"add rsp, {self.frame_size}", ins.src)
                            cfa -= self.frame_size
                            out.append((Mark("cfa", sig.name, cfa), ins.src))
                        for r in reversed(self.saves):
                            put(f"pop {r}", ins.src)
                            cfa -= 8
                            out.append((Mark("restore", sig.name, cfa, r), ins.src))
                        put("ret", ins.src)
                if ln.comment:
                    out.append((" " * ln.code_col + ln.comment, ins.src))

        out.append((Mark("proc_end", sig.name), self.ins[-1].src))
        self.cfa_base = base
        names_all = [v for v in names if v in self.color]
        debug, depths = self.debug_table(names_all)
        return ProcResult(sig.name, out, dict(self.color), self.saves, self.frame_size,
                          self.layout, self.reserved, self.across,
                          [x.name for x in sig.params], names_all, debug, depths,
                          {v: p.vars[v].type for v in names_all}, base, p.export, p.line.num,
                          {n: s.size for n, s in p.stacks.items()})

    def debug_table(self, order):
        """Which variable is in which register at the start of each source line:
        the variables live there (values that are still needed). On the header
        line (the prologue) parameters are still in their arrival registers."""
        rank = {v: k for k, v in enumerate(order)}
        arrival = dict(zip([x.name for x in self.sig.params], self.sig.arg_regs()))
        debug = {self.p.line.num: [(v, arrival[v], self.var_type(v)) for v in self.params_live]}
        depths = {}
        for i, ins in enumerate(self.ins[1:], 1):
            if ins.op == "comment" or ins.src in debug:
                continue
            live = sorted((v for v in self.live_in[i] if v in self.color), key=rank.get)
            debug[ins.src] = [(v, self.color[v], self.var_type(v)) for v in live]
            depths[ins.src] = self.depth[i]
        return debug, depths

    def put_group(self, out, lines, ins, put):
        ln = ins.line
        k = -1
        for text in lines:
            if text in (CFA_PAD, CFA_UNPAD):
                self.cur_cfa += 8 if text == CFA_PAD else -8
                out.append((Mark("cfa", self.sig.name, self.cur_cfa), ins.src))
                continue
            k += 1
            comment = ""
            if k == 0:
                parts = []
                if self.opts.annotate:
                    parts.append(f"; {ln.code}")
                if ln.comment:
                    parts.append(ln.comment)
                comment = "  ".join(parts)
            put(text, ins.src, comment)

    def falls_through(self, i):
        for j in range(i + 1, len(self.ins)):
            op = self.ins[j].op
            if op == "end":
                return True
            if op not in ("comment", "label"):
                return False
        return True

    def emit_asm(self, ins: Ins, depth: int) -> str | None:
        ln = ins.line
        eff = ins.eff
        s = ln.raw
        for op in reversed(eff.ops):
            new = self.rewrite(op, depth)
            if ins.plain_plt and op is eff.ops[0]:
                new += " wrt ..plt"
            s = s[:op.col] + new + s[op.col + len(op.text):]
        if ln.mnemonic == "mov" and len(eff.ops) == 2 \
                and all(o.kind in ("var", "reg") for o in eff.ops):
            a, b = (self.rewrite(o, depth).strip().lower() for o in eff.ops)
            if a == b and regs.lookup(a) and regs.lookup(a)[1] != 32:
                return None
        if ln.label:
            s = "    " + s[ln.code_col:]
        if eff.kind == "call" and depth % 16 != 0:
            self.rep.warn(ln.num, f"stack is misaligned at this call ({depth} bytes pushed in the "
                          "proc body)", ["call f(...) syntax adds the padding automatically"])
        return s


# ---------------------------------------------------- raw calls outside procs

def lower_raw_call(line: Line, mod: Module, rep: Reporter, opts: Options):
    scope = Scope(labels=mod.labels | mod.externs | set(mod.sigs), constants=mod.constants)
    c = parse_call(line, scope, mod, rep)
    for a in c.args:
        if a.kind == "stack":
            rep.error(line.num, "stack locals only exist inside procs")

    def rewrite(op, depth):
        return "".join(t.text for t in op.toks)
    low = Lowerer(mod, opts, {}, rewrite, lambda v: "i64")
    scratch = [r for r in ["r11", "r10", "rax"] if r in c.clobbers]
    try:
        lines = low.call(c, 0, False, scratch)
    except MoveError as e:
        rep.error(line.num, f"cannot arrange call arguments: {e}")
    indent = line.raw[:line.code_col] if not line.label else "    "
    out = []
    if line.label:
        out.append((f"{line.label}:", line.num))
    for k, text in enumerate(lines):
        extra = ""
        if k == 0:
            parts = ([f"; {line.code}"] if opts.annotate else []) + ([line.comment] if line.comment else [])
            extra = ("    " + "  ".join(parts)) if parts else ""
        out.append((indent + text + extra, line.num))
    return out
