"""Parallel move resolution.

A call needs several registers loaded "at the same time": every source must be
read before any destination it depends on is overwritten. Moves are emitted in
dependency order; cycles are broken with xchg (when a register-to-register move
closes the cycle) or by copying one register to a free scratch register.
"""

from dataclasses import dataclass, field

from . import regs


@dataclass
class Move:
    dst: str                  # canonical 64-bit destination register
    kind: str                 # reg | load | lea | imm
    src: str = ""             # reg: canonical register; load/lea: memory text; imm: expression
    op: str = "mov"           # reg: mov | mov32 | movsx | movsxd | movzx ; load: mov | movsx | movzx
    width: int = 64           # dst width written (64 or 32); for reg ext: source width
    src_width: int = 64       # load size / extension source width
    reads: set = field(default_factory=set)

    def __post_init__(self):
        if self.kind == "reg" and not self.reads:
            self.reads = {self.src}

    @property
    def is_plain(self):
        return self.kind == "reg" and self.op == "mov"

    def rename(self, mapping: dict):
        """Rename registers read by this move (canon -> canon)."""
        if not any(r in mapping for r in self.reads):
            return
        if self.kind == "reg":
            self.src = mapping.get(self.src, self.src)
        elif self.kind in ("load", "lea"):
            self.src = rename_regs(self.src, mapping)
        self.reads = {mapping.get(r, r) for r in self.reads}

    def render(self) -> str | None:
        d64, d32 = regs.view(self.dst, 64), regs.view(self.dst, 32)
        if self.kind == "reg":
            s = self.src
            if self.op == "mov":
                return None if s == self.dst else f"mov {d64}, {regs.view(s, 64)}"
            if self.op == "mov32":
                return f"mov {d32}, {regs.view(s, 32)}"
            if self.op == "movsxd":
                return f"movsxd {d64}, {regs.view(s, 32)}"
            if self.op == "movsx":
                return f"movsx {d64}, {regs.view(s, self.src_width)}"
            if self.op == "movzx":
                return f"movzx {d32}, {regs.view(s, self.src_width)}"
            raise ValueError(self.op)
        if self.kind == "load":
            if self.op == "mov":
                dst = d64 if self.width == 64 else d32
                return f"mov {dst}, {self.src}"
            dst = d64 if self.op in ("movsx", "movsxd") else d32
            return f"{self.op} {dst}, {self.src}"
        if self.kind == "lea":
            return f"lea {d64}, {self.src}"
        if self.kind == "imm":
            from .lexer import parse_int
            v = parse_int(self.src)
            if v == 0:
                return f"xor {d32}, {d32}"
            if self.width == 32 or (v is not None and 0 <= v < 2 ** 32):
                return f"mov {d32}, {self.src}"
            return f"mov {d64}, {self.src}"
        raise ValueError(self.kind)


def rename_regs(text: str, mapping: dict) -> str:
    from .lexer import tokenize
    out = []
    for t in tokenize(text):
        r = regs.lookup(t.text) if t.kind == "ident" else None
        out.append(regs.view(mapping[r[0]], r[1]) if r and r[0] in mapping else t.text)
    return "".join(out)


class MoveError(Exception):
    pass


_KIND_ORDER = {"reg": 0, "load": 1, "lea": 2, "imm": 3}


def schedule(moves: list[Move], scratch: list[str]) -> list[str]:
    """Return instruction texts implementing the parallel move.

    `scratch` lists registers that may be freely overwritten (in preference
    order); they are only used if a cycle cannot be broken with xchg."""
    dsts = [m.dst for m in moves]
    if len(set(dsts)) != len(dsts):
        raise MoveError("two moves write the same register")
    pending = [m for m in moves if not (m.is_plain and m.src == m.dst)]
    out: list[str] = []
    while pending:
        pending.sort(key=lambda m: _KIND_ORDER[m.kind])
        ready = next((m for m in pending
                      if not any(m.dst in o.reads for o in pending if o is not m)), None)
        if ready is not None:
            pending.remove(ready)
            text = ready.render()
            if text:
                out.append(text)
            continue
        pending_dsts = {m.dst for m in pending}
        swap = next((m for m in pending if m.is_plain and m.src in pending_dsts), None)
        if swap is not None:
            a, b = swap.dst, swap.src
            out.append(f"xchg {regs.view(a, 64)}, {regs.view(b, 64)}")
            pending.remove(swap)
            for o in pending:
                o.rename({a: b, b: a})
            continue
        busy = pending_dsts | set().union(*(m.reads for m in pending))
        free = next((s for s in scratch if s not in busy), None)
        if free is None:
            raise MoveError("no free scratch register to break a move cycle")
        r = next(m.dst for m in pending if any(m.dst in o.reads for o in pending if o is not m))
        out.append(f"mov {regs.view(free, 64)}, {regs.view(r, 64)}")
        for o in pending:
            o.rename({r: free})
    return out
