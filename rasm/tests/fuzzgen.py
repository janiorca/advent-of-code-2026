"""Random rasm programs plus a reference interpreter for them.

A program is an exported proc f(a, b, c) -> i64 over a few i64 variables, with
arithmetic, 32-bit views, forward branches, counted loops, a stack buffer, calls
to the C function mix() and calls to a local proc g() that dirties registers.
"""

import random

M = 1 << 64


def wrap(x):
    return x % M


def signed(x):
    x %= M
    return x - M if x >= 1 << 63 else x


IMMS = [0, 1, 2, 3, 7, -1, -5, 100, 255, 4096, 123456789, 1 << 40, -(1 << 35)]


class Program:
    def __init__(self, seed: int):
        rng = self.rng = random.Random(seed)
        self.params = ["a", "b", "c"]
        self.locals = [f"v{i}" for i in range(rng.randint(2, 7))]
        self.vars = self.params + self.locals
        self.g_policy = rng.choice(["abi", "all"])
        self.stmts = []
        self.uses_loop = False
        self.nlabel = 0
        self.generate()

    # ------------------------------------------------------------ generation
    def v(self):
        return self.rng.choice(self.vars)

    def src(self):
        k = self.rng.random()
        if k < 0.7:
            return ("v", self.v())
        if k < 0.85:
            return ("i", self.rng.choice(IMMS))
        return ("m", self.rng.randrange(4))

    def simple(self):
        rng = self.rng
        k = rng.randrange(14)
        if k == 0:
            return ("movi", self.v(), rng.choice(IMMS))
        if k == 1:
            return ("mov", self.v(), self.v())
        if k in (2, 3):
            return ("alu", rng.choice(["add", "sub", "xor", "and", "or", "imul"]), self.v(), self.v())
        if k == 4:
            return ("lea", self.v(), self.v(), self.v(), rng.choice([1, 2, 4, 8]))
        if k == 5:
            return ("un", rng.choice(["inc", "dec", "neg", "not"]), self.v())
        if k == 6:
            return ("shl", self.v(), rng.randrange(64))
        if k == 7:
            return ("mix", self.v(), self.src(), self.src())
        if k == 8:
            return ("g", self.v(), self.src(), self.src())
        if k == 9:
            return ("xchg", self.v(), self.v())
        if k == 10:
            return ("st", rng.randrange(4), self.v())
        if k == 11:
            return ("ld", self.v(), rng.randrange(4))
        if k == 12:
            return ("mov32", self.v(), self.v())
        return ("add32", self.v(), self.v())

    def label(self):
        self.nlabel += 1
        return f".L{self.nlabel}"

    def generate(self):
        rng = self.rng
        s = self.stmts
        for x in self.locals:
            s.append(("movi", x, rng.choice(IMMS)))
        for slot in range(4):
            s.append(("st0", slot))
        pending = []  # [label, statements left before placing it]
        for _ in range(rng.randint(4, 28)):
            r = rng.random()
            if r < 0.12:
                lab = self.label()
                s.append(("jl", self.v(), self.v(), lab))
                pending.append([lab, rng.randint(1, 5)])
            elif r < 0.2:
                for lab, _ in pending:
                    s.append(("label", lab))
                pending = []
                self.uses_loop = True
                lab = self.label()
                s.append(("loop_start", lab, rng.randint(1, 4)))
                for _ in range(rng.randint(1, 4)):
                    s.append(self.simple())
                s.append(("loop_end", lab))
            else:
                s.append(self.simple())
            for p in pending:
                p[1] -= 1
            for p in [p for p in pending if p[1] <= 0]:
                s.append(("label", p[0]))
                pending.remove(p)
        for lab, _ in pending:
            s.append(("label", lab))
        r = self.v()
        for x in rng.sample(self.vars, rng.randint(0, 2)):
            s.append(("alu", "add", r, x))
        s.append(("ret", r))

    # -------------------------------------------------------------- rendering
    @staticmethod
    def arg(a):
        k, x = a
        if k == "v":
            return x
        if k == "i":
            return str(x)
        return f"[buf+{8 * x}]"

    def render(self) -> str:
        out = ["default rel", "extern C mix(i64, i64) -> i64", "section .text", "",
               f"proc g(x, y) -> i64 preserves {self.g_policy}",
               "    var t", "    mov  t, x", "    imul t, 3", "    add  t, y",
               "    mov  r10, 12345", "    mov  rbx, 999", "    return t", "endproc", "",
               "export proc f(a, b, c) -> i64",
               "    var " + ", ".join(self.locals + (["lc"] if self.uses_loop else [])),
               "    stack buf: 32"]
        for st in self.stmts:
            k = st[0]
            if k == "movi":
                out.append(f"    mov  {st[1]}, {st[2]}")
            elif k == "mov":
                out.append(f"    mov  {st[1]}, {st[2]}")
            elif k == "alu":
                out.append(f"    {st[1]}  {st[2]}, {st[3]}")
            elif k == "lea":
                out.append(f"    lea  {st[1]}, [{st[2]} + {st[3]}*{st[4]}]")
            elif k == "un":
                out.append(f"    {st[1]}  {st[2]}")
            elif k == "shl":
                out.append(f"    shl  {st[1]}, {st[2]}")
            elif k in ("mix", "g"):
                out.append(f"    call {k}({self.arg(st[2])}, {self.arg(st[3])}) -> {st[1]}")
            elif k == "xchg":
                out.append(f"    xchg {st[1]}, {st[2]}")
            elif k == "st0":
                out.append(f"    mov  qword [buf+{8 * st[1]}], 0")
            elif k == "st":
                out.append(f"    mov  [buf+{8 * st[1]}], {st[2]}")
            elif k == "ld":
                out.append(f"    mov  {st[1]}, [buf+{8 * st[2]}]")
            elif k == "mov32":
                out.append(f"    mov  {st[1]}.d, {st[2]}.d")
            elif k == "add32":
                out.append(f"    add  {st[1]}.d, {st[2]}.d")
            elif k == "jl":
                out.append(f"    cmp  {st[1]}, {st[2]}")
                out.append(f"    jl   {st[3]}")
            elif k == "label":
                out.append(f"{st[1]}:")
            elif k == "loop_start":
                out.append(f"    mov  lc, {st[2]}")
                out.append(f"{st[1]}:")
            elif k == "loop_end":
                out.append("    dec  lc")
                out.append(f"    jnz  {st[1]}")
            elif k == "ret":
                out.append(f"    return {st[1]}")
        out.append("endproc")
        return "\n".join(out) + "\n"

    # ------------------------------------------------------------ interpreter
    def run(self, a, b, c) -> int:
        env = {"a": wrap(a), "b": wrap(b), "c": wrap(c)}
        buf = [0] * 4
        stmts = self.stmts
        labels = {st[1]: i for i, st in enumerate(stmts) if st[0] in ("label", "loop_start")}
        lc = 0

        def val(arg):
            k, x = arg
            return env[x] if k == "v" else wrap(x) if k == "i" else buf[x]

        pc = 0
        steps = 0
        while True:
            steps += 1
            assert steps < 100000
            st = stmts[pc]
            k = st[0]
            pc += 1
            if k == "movi":
                env[st[1]] = wrap(st[2])
            elif k == "mov":
                env[st[1]] = env[st[2]]
            elif k == "alu":
                x, y = env[st[2]], env[st[3]]
                env[st[2]] = wrap({"add": x + y, "sub": x - y, "xor": x ^ y, "and": x & y,
                                   "or": x | y, "imul": x * y}[st[1]])
            elif k == "lea":
                env[st[1]] = wrap(env[st[2]] + env[st[3]] * st[4])
            elif k == "un":
                x = env[st[2]]
                env[st[2]] = wrap({"inc": x + 1, "dec": x - 1, "neg": -x, "not": ~x}[st[1]])
            elif k == "shl":
                env[st[1]] = wrap(env[st[1]] << st[2])
            elif k == "mix":
                env[st[1]] = wrap(val(st[2]) * 31 + (val(st[3]) ^ 0x5bd1e995))
            elif k == "g":
                env[st[1]] = wrap(val(st[2]) * 3 + val(st[3]))
            elif k == "xchg":
                env[st[1]], env[st[2]] = env[st[2]], env[st[1]]
            elif k == "st0":
                buf[st[1]] = 0
            elif k == "st":
                buf[st[1]] = env[st[2]]
            elif k == "ld":
                env[st[1]] = buf[st[2]]
            elif k == "mov32":
                env[st[1]] = env[st[2]] & 0xFFFFFFFF
            elif k == "add32":
                env[st[1]] = (env[st[1]] + env[st[2]]) & 0xFFFFFFFF
            elif k == "jl":
                if signed(env[st[1]]) < signed(env[st[2]]):
                    pc = labels[st[3]] + 1
            elif k == "label":
                pass
            elif k == "loop_start":
                lc = st[2]
            elif k == "loop_end":
                lc -= 1
                if lc:
                    pc = labels[st[1]] + 1
            elif k == "ret":
                return signed(env[st[1]])
