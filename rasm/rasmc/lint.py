"""ABI checks on plain NASM code (and on the bodies of procs).

For plain .asm every non-local label in a .text section starts a function that
runs until the next non-local label.
"""

from dataclasses import dataclass, field

from . import isa, regs
from .analysis import Eff, OperandError, P, Scope, asm_effects
from .diag import Reporter
from .front import CALLP_RE, Module, parse_module
from .lexer import Line


@dataclass
class LIns:
    src: int
    line: Line | None
    eff: Eff
    label: str | None = None
    succ: list = field(default_factory=list)
    is_call: bool = False


@dataclass
class RawFn:
    name: str
    start: int
    ins: list = field(default_factory=list)
    written: set = field(default_factory=set)
    pushed: set = field(default_factory=set)
    clobbers: set = field(default_factory=set)
    has_calls: bool = False


def _call_target(ins: LIns):
    return ins.eff.target if not ins.eff.indirect else None


# ------------------------------------------------------- shared dataflow checks

def check_reads_after_call(seq, rep: Reporter, clobbers_of, what="call"):
    """Warn when a register a call may clobber is read before being rewritten.
    `seq` items need .src .eff .succ .is_call; clobbers_of(ins) -> set."""
    n = len(seq)
    state = [None] * n          # reg -> line of the clobbering call
    state[0] = {}
    work = [0]
    reported = set()
    while work:
        i = work.pop()
        ins = seq[i]
        cur = dict(state[i])
        reads = {x for k, x in ins.eff.uses - ins.eff.partial if k == "p"}
        for r in sorted(reads):
            if r in cur and (r, ins.src) not in reported:
                reported.add((r, ins.src))
                line, tgt = cur[r]
                rep.warn(ins.src, f"reads {r}, which the call to '{tgt}' on line {line} may "
                         "have clobbered", [f"{r} is caller-saved; keep the value in a callee-saved "
                                            "register or reload it after the call"])
        for k, x in ins.eff.defs:
            if k == "p":
                cur.pop(x, None)
        if ins.is_call:
            defs = {x for k, x in ins.eff.defs if k == "p"}
            for r in clobbers_of(ins) - {"rax"} - defs:
                cur[r] = (ins.src, ins.eff.target or "?")
        for s in ins.succ:
            if state[s] is None:
                state[s] = dict(cur)
                work.append(s)
            else:
                merged = dict(state[s])
                for r, v in cur.items():
                    merged.setdefault(r, v)
                if merged != state[s]:
                    state[s] = merged
                    work.append(s)


def check_rip_index(line: Line, eff: Eff, rep: Reporter):
    for op in eff.ops:
        if op.kind == "mem" and op.mem_labels and any(k == "p" or k == "v" for k, _ in op.reads):
            rep.warn(line.num, f"'{op.text}' combines a label with a register: it cannot be "
                     "RIP-relative and will not link into a PIE",
                     [f"load the address first: lea reg, [{op.mem_labels[0]}]"])


# -------------------------------------------------------------- raw functions

def split_functions(mod: Module, rep: Reporter, pie: bool) -> list[RawFn]:
    scope = Scope(labels=mod.labels | mod.externs, constants=mod.constants)
    fns: list[RawFn] = []
    section = ".text"
    cur: RawFn | None = None
    for item in mod.items:
        if item.kind == "proc":
            cur = None
            continue
        ln = item.line
        mn = ln.mnemonic
        if mn in ("section", "segment") or (ln.code.startswith("[") and "section" in ln.code):
            name = ln.ops_text.split()[0] if mn else ln.code.strip("[]").split()[1]
            section = name.lower()
            cur = None
            continue
        if not section.startswith(".text"):
            continue
        if ln.label and not ln.label.startswith("."):
            cur = RawFn(ln.label, ln.num)
            fns.append(cur)
        if cur is None:
            continue
        if ln.label and ln.label.startswith("."):
            cur.ins.append(LIns(ln.num, ln, Eff(), label=ln.label))
        if mn is None or mn.startswith("%") or mn in ("global", "extern", "default", "align"):
            continue
        if item.kind == "callp":
            m = CALLP_RE.match(ln.ops_text)
            eff = Eff(kind="call", target=m.group(1))
            eff.defs = {P(r) for r in regs.ARG_REGS} | {P("rax")}
            cur.ins.append(LIns(ln.num, ln, eff, is_call=True))
            continue
        try:
            eff = asm_effects(ln, scope, mod.constants)
        except OperandError:
            continue
        ins = LIns(ln.num, ln, eff, is_call=eff.kind == "call")
        cur.ins.append(ins)
        if mod.default_rel or pie:
            check_rip_index(ln, eff, rep)
        if ins.is_call and pie and eff.target in mod.externs and "wrt" not in ln.ops_text.lower():
            rep.warn(ln.num, f"call to extern '{eff.target}' without 'wrt ..plt'",
                     ["position independent executables call shared library functions "
                      "through the PLT"])
    return fns


def build_cfg(fn: RawFn):
    idx = {ins.label: i for i, ins in enumerate(fn.ins) if ins.label}
    n = len(fn.ins)
    for i, ins in enumerate(fn.ins):
        k = ins.eff.kind
        nxt = [i + 1] if i + 1 < n else []
        if ins.label:
            ins.succ = nxt
        elif k == "ret":
            ins.succ = []
        elif k == "jmp":
            ins.succ = [idx[ins.eff.target]] if ins.eff.target in idx else []
        elif k == "jcc":
            ins.succ = nxt + ([idx[ins.eff.target]] if ins.eff.target in idx else [])
        else:
            ins.succ = nxt


def lint_module(mod: Module, rep: Reporter, pie: bool = True):
    fns = split_functions(mod, rep, pie)
    by_name = {f.name: f for f in fns}
    for fn in fns:
        build_cfg(fn)
        for ins in fn.ins:
            fn.written |= {x for k, x in ins.eff.defs if k == "p"} - {"rsp"}
            if ins.eff.kind == "push" and ins.eff.ops and ins.eff.ops[0].kind == "reg":
                fn.pushed.add(ins.eff.ops[0].canon)
            fn.has_calls |= ins.is_call

    def callee_clob(ins):
        tgt = _call_target(ins)
        if tgt in by_name:
            return by_name[tgt].clobbers
        return set(regs.CALLER_SAVED)

    # effective clobber sets, to a fixpoint over local calls
    for fn in fns:
        fn.clobbers = fn.written - fn.pushed
    changed = True
    while changed:
        changed = False
        for fn in fns:
            c = set(fn.clobbers)
            for ins in fn.ins:
                if ins.is_call:
                    c |= callee_clob(ins) - fn.pushed
            if c != fn.clobbers:
                fn.clobbers, changed = c, True

    needs_align = {f.name for f in fns if f.has_calls}
    changed = True
    while changed:  # a function needs an aligned entry if it (transitively) calls out
        changed = False
        for fn in fns:
            if fn.name in needs_align:
                continue
            for ins in fn.ins:
                if ins.is_call and (_call_target(ins) not in by_name or _call_target(ins) in needs_align):
                    needs_align.add(fn.name)
                    changed = True
                    break

    for fn in fns:
        if not fn.ins:
            continue
        unsaved = [r for r in regs.CALLEE_SAVED if r in fn.written - fn.pushed]
        if unsaved:
            line = next(i.src for i in fn.ins if {P(r) for r in unsaved} & i.eff.defs)
            rep.warn(line, f"'{fn.name}' writes callee-saved {' '.join(unsaved)} without saving it",
                     ["the System V ABI requires rbx, rbp and r12-r15 to be preserved; "
                      "push/pop them or use caller-saved registers"])
        check_reads_after_call(fn.ins, rep, callee_clob)
        _check_stack(fn, rep, mod, needs_align, by_name)


def _check_stack(fn: RawFn, rep, mod, needs_align, by_name):
    n = len(fn.ins)
    depth = [None] * n
    depth[0] = 0
    al_set = [None] * n          # must-analysis: rax written since entry/last call
    al_set[0] = False
    work = [0]
    while work:
        i = work.pop()
        ins = fn.ins[i]
        d = depth[i]
        a = al_set[i]
        if ins.is_call and d is not None:
            tgt = _call_target(ins)
            if (tgt is None or tgt not in by_name or tgt in needs_align) and (8 + d) % 16 != 0:
                rep.warn(ins.src, f"stack is misaligned at this call ({8 + d} bytes below the "
                         "16-byte boundary at entry, including the return address)",
                         ["rsp must be a multiple of 16 at a call"])
        if ins.is_call:
            tgt = _call_target(ins)
            sig = mod.sigs.get(tgt)
            varargs = (sig is not None and sig.varargs) or (tgt in isa.VARARGS_LIBC and tgt in mod.externs)
            if varargs and not a and ins.eff.kind == "call":
                rep.warn(ins.src, f"'{tgt}' takes variable arguments but al (the number of "
                         "vector registers used) is not set", ["add xor eax, eax before the call"])
            a = False
        elif P("rax") in ins.eff.defs:
            a = True
        delta = ins.eff.stack_delta if not ins.label else 0
        nd = None if d is None or delta is None else d + delta
        for s in ins.succ:
            if depth[s] is None and al_set[s] is None:
                depth[s], al_set[s] = nd, a
                work.append(s)
            else:
                new_a = al_set[s] and a
                if depth[s] != nd and depth[s] is not None and nd is not None:
                    rep.warn(fn.ins[s].src, f"stack depth differs where paths join "
                             f"({depth[s]} vs {nd} bytes)", once_key=("join", fn.name, s))
                if new_a != al_set[s]:
                    al_set[s] = new_a
                    work.append(s)


def lint_file(text: str, path: str, rep: Reporter, pie: bool = True):
    mod = parse_module(text, path, rep)
    if any(item.kind == "proc" for item in mod.items):
        from .compile import Options
        from .emit import compile_module
        compile_module(text, path, Options(pie=pie), rep)   # proc diagnostics
    lint_module(mod, rep, pie)
