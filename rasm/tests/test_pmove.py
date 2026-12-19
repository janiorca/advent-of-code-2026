"""Parallel moves: every permutation and random mixes, checked by simulation."""

import itertools
import random
import re

from rasmc import regs
from rasmc.pmove import Move, schedule

REGS = regs.CALLER_SAVED + regs.CALLEE_SAVED


def simulate(lines, state):
    st = dict(state)

    def val(text):
        text = text.strip()
        m = re.fullmatch(r"(?:qword )?\[(\w+)\+8\]", text)
        if m:
            return ("load", st[regs.lookup(m.group(1))[0]])
        r = regs.lookup(text)
        if r:
            return st[r[0]]
        return ("imm", int(text))

    for ln in lines:
        mn, ops = ln.split(None, 1)
        a, b = [x.strip() for x in ops.split(",", 1)]
        da = regs.lookup(a)[0]
        if mn == "mov":
            st[da] = val(b)
        elif mn == "xchg":
            db = regs.lookup(b)[0]
            st[da], st[db] = st[db], st[da]
        elif mn == "xor":
            st[da] = ("imm", 0)
        elif mn == "lea":
            m = re.fullmatch(r"\[(\w+)\+8\]", b)
            st[da] = ("lea", st[regs.lookup(m.group(1))[0]])
        else:
            raise AssertionError(ln)
    return st


def run_case(moves, scratch):
    init = {r: r for r in REGS}
    expected = {}
    for m in moves:
        if m.kind == "reg":
            expected[m.dst] = init[m.src]
        elif m.kind == "load":
            expected[m.dst] = ("load", init[next(iter(m.reads))])
        elif m.kind == "lea":
            expected[m.dst] = ("lea", init[next(iter(m.reads))])
        else:
            expected[m.dst] = ("imm", int(m.src))
    out = schedule(moves, scratch)
    st = simulate(out, init)
    for d, v in expected.items():
        assert st[d] == v, (moves, out)
    for r in REGS:      # nothing else may change, except designated scratch registers
        if r not in expected and r not in scratch:
            assert st[r] == init[r], (r, out)
    return out


def test_all_permutations_of_four():
    rs = ["rdi", "rsi", "rdx", "rcx"]
    for perm in itertools.permutations(rs):
        moves = [Move(d, "reg", s) for d, s in zip(rs, perm)]
        out = run_case(moves, [])
        assert len(out) <= 3        # a 4-cycle needs at most 3 xchg


def test_all_permutations_of_six():
    rs = regs.ARG_REGS
    for perm in itertools.permutations(rs):
        run_case([Move(d, "reg", s) for d, s in zip(rs, perm)], [])


def test_cycle_through_memory_needs_scratch():
    moves = [Move("rdi", "load", "[rsi+8]", reads={"rsi"}),
             Move("rsi", "load", "[rdi+8]", reads={"rdi"})]
    out = run_case(moves, ["r11"])
    assert any("r11" in x for x in out)


def test_load_reads_before_overwrite():
    moves = [Move("rdi", "load", "[rsi+8]", reads={"rsi"}), Move("rsi", "lea", "[rbx+8]", reads={"rbx"})]
    out = run_case(moves, [])
    assert out[0].startswith("mov rdi")


def test_random_mixes():
    rng = random.Random(1234)
    for _ in range(3000):
        n = rng.randint(1, 6)
        dsts = rng.sample(regs.ARG_REGS, n)
        moves = []
        for d in dsts:
            k = rng.random()
            src = rng.choice(REGS[:12])
            if k < 0.6:
                moves.append(Move(d, "reg", src))
            elif k < 0.75:
                moves.append(Move(d, "load", f"[{src}+8]", reads={src}))
            elif k < 0.85:
                moves.append(Move(d, "lea", f"[{src}+8]", reads={src}))
            else:
                moves.append(Move(d, "imm", str(rng.randint(0, 5))))
        busy = set(dsts) | {r for m in moves for r in m.reads}
        scratch = [r for r in ["r11", "r10", "rax"] if r not in busy]
        run_case(moves, scratch)
