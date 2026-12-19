"""Operand classification and per-instruction register effects, shared by the
proc compiler and the lint pass."""

from dataclasses import dataclass, field

from . import abi, isa, regs
from .lexer import Tok, tokenize


def V(name):
    return ("v", name)


def P(canon):
    return ("p", canon)


@dataclass
class Scope:
    """What identifiers mean inside an operand."""
    vars: dict = field(default_factory=dict)      # name -> VarDecl
    stacks: dict = field(default_factory=dict)    # name -> StackDecl
    labels: set = field(default_factory=set)      # module labels + externs
    constants: dict = field(default_factory=dict)

    def var_ref(self, ident: str):
        """Resolve `x` or `x.b/.w/.d/.q` -> (name, width, explicit) or None."""
        if ident in self.vars:
            return ident, abi.width(self.vars[ident].type), False
        if "." in ident:
            base, _, sfx = ident.rpartition(".")
            if base in self.vars and sfx in ("b", "w", "d", "q"):
                return base, {"b": 8, "w": 16, "d": 32, "q": 64}[sfx], True
        return None


@dataclass
class Opnd:
    text: str
    col: int
    kind: str                  # reg | var | mem | imm | stack
    canon: str | None = None   # reg
    width: int | None = None   # reg width / var view width / mem size keyword
    var: str | None = None
    explicit: bool = False
    high8: bool = False
    reads: set = field(default_factory=set)       # address locs for mem
    mem_labels: list = field(default_factory=list)
    has_stack: bool = False
    toks: list = field(default_factory=list)

    @property
    def loc(self):
        if self.kind == "reg":
            return P(self.canon)
        if self.kind == "var":
            return V(self.var)
        return None


class OperandError(Exception):
    pass


def analyze_operand(text: str, col: int, scope: Scope) -> Opnd:
    toks = tokenize(text)
    op = Opnd(text=text, col=col, kind="imm", toks=toks)
    idents = [t for t in toks if t.kind == "ident"]
    if any(t.kind == "punct" and t.text == "[" for t in toks):
        op.kind = "mem"
        for t in idents:
            low = t.text.lower()
            if t.depth == 0:
                if low in regs.SIZE_OF_KEYWORD:
                    op.width = regs.SIZE_OF_KEYWORD[low]
                continue
            r = regs.lookup(low)
            if r:
                op.reads.add(P(r[0]))
                continue
            vr = scope.var_ref(t.text)
            if vr:
                op.reads.add(V(vr[0]))
                continue
            if t.text in scope.stacks:
                op.has_stack = True
                continue
            if t.text in scope.labels:
                op.mem_labels.append(t.text)
        return op
    core = [t for t in idents if t.text.lower() not in regs.OPERAND_KEYWORDS]
    others = [t for t in toks if t.kind not in ("ws", "ident")]
    if len(core) == 1 and not others:
        t = core[0]
        r = regs.lookup(t.text)
        if r:
            op.kind, op.canon, op.width = "reg", r[0], r[1]
            op.high8 = t.text.lower() in regs.HIGH8
            return op
        vr = scope.var_ref(t.text)
        if vr:
            op.kind, op.var, op.width, op.explicit = "var", vr[0], vr[1], vr[2]
            return op
        if t.text in scope.stacks:
            op.kind = "stack"
            return op
    for t in core:
        if regs.lookup(t.text) or scope.var_ref(t.text):
            raise OperandError(f"register or variable '{t.text}' used inside an expression "
                               f"'{text}'")
        if t.text in scope.stacks:
            raise OperandError(f"stack local '{t.text}' can only be used inside [ ] "
                               f"or as a call argument")
    return op


@dataclass
class Eff:
    uses: set = field(default_factory=set)
    defs: set = field(default_factory=set)
    named: dict = field(default_factory=dict)     # phys canon -> reason (explicit/implicit)
    clobbers: set = field(default_factory=set)    # phys regs destroyed (unknown insns)
    kind: str = "normal"
    target: str | None = None
    indirect: bool = False
    unknown: bool = False
    stack_delta: int | None = 0                   # None: rsp changed in an untracked way
    copy: tuple | None = None                     # (dst var, src var) for plain moves
    partial: set = field(default_factory=set)     # uses that only come from partial writes
    ops: list = field(default_factory=list)


def write_is_partial(op: Opnd, scope: Scope) -> bool:
    if op.kind == "reg":
        return op.width < 32
    if op.kind == "var":
        declared = abi.width(scope.vars[op.var].type)
        return op.width < 32 and op.width < declared
    return False


def asm_effects(line, scope: Scope, consts=None) -> Eff:
    """Effects of a plain instruction line. Raises OperandError on bad operands."""
    ops = [analyze_operand(t, c, scope) for t, c in line.operands]
    mn = line.mnemonic
    eff = Eff(ops=ops)
    spec = isa.lookup(mn, len(ops))
    if spec is None:
        eff.unknown = True
        roles = tuple(["rw"] + ["r"] * (len(ops) - 1)) if ops else ()
        iuse, idef, kind = (), (), "normal"
        eff.clobbers = set(regs.CALLER_SAVED)
    else:
        roles, iuse, idef, kind = spec
    eff.kind = kind

    for op, role in zip(ops, roles):
        if op.kind == "mem":
            eff.uses |= op.reads
            for loc in op.reads:
                if loc[0] == "p":
                    eff.named.setdefault(loc[1], "explicit")
            continue
        loc = op.loc
        if loc is None:
            continue
        if loc[0] == "p":
            eff.named.setdefault(loc[1], "explicit")
        if "r" in role:
            eff.uses.add(loc)
            eff.partial.discard(loc)
        if "w" in role:
            eff.defs.add(loc)
            if role == "w" and write_is_partial(op, scope):
                if loc not in eff.uses:
                    eff.partial.add(loc)
                eff.uses.add(loc)

    for op in ops:      # an address register is a real read
        eff.partial -= op.reads

    # Zeroing idioms define without reading: xor x, x / sub x, x
    if mn in ("xor", "sub") and len(ops) == 2 and ops[0].loc and ops[0].loc == ops[1].loc \
            and ops[0].width == ops[1].width and not write_is_partial(ops[0], scope):
        eff.uses.discard(ops[0].loc)

    for r in iuse:
        eff.uses.add(P(r))
        eff.partial.discard(P(r))
        eff.named.setdefault(r, "implicit")
    for r in idef:
        eff.defs.add(P(r))
        eff.named.setdefault(r, "implicit")

    if mn == "mov" and len(ops) == 2 and ops[0].kind == ops[1].kind == "var" \
            and not ops[0].explicit and not ops[1].explicit \
            and ops[0].width == ops[1].width:
        eff.copy = (ops[0].var, ops[1].var)

    if kind in ("jmp", "jcc", "call") and ops:
        t = ops[0]
        if t.kind in ("reg", "var", "mem"):
            eff.indirect = True
        else:
            words = [x.text for x in t.toks if x.kind == "ident"
                     and x.text.lower() not in ("short", "near", "far", "strict", "wrt")]
            eff.target = words[0] if words else t.text

    # stack depth tracking
    if kind == "push":
        eff.stack_delta = 8
    elif kind == "pop":
        eff.stack_delta = -8
    elif P("rsp") in eff.defs:
        eff.stack_delta = None
        if mn in ("sub", "add") and len(ops) == 2 and ops[0].kind == "reg" \
                and ops[0].canon == "rsp" and ops[1].kind == "imm":
            from .front import eval_const
            v = eval_const(ops[1].text, consts or {})
            if v is not None:
                eff.stack_delta = v if mn == "sub" else -v
    eff.named.pop("rsp", None)
    return eff
