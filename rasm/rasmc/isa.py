"""Instruction table: operand roles, implicit register effects and control-flow kind.

Roles: 'r' read, 'w' write, 'rw' read+write. Conditional writes (cmovcc) and
instructions that may leave the destination unchanged (bsf/bsr) are 'rw'.
"""

from dataclasses import dataclass

COND = ["a", "ae", "b", "be", "c", "e", "g", "ge", "l", "le", "na", "nae", "nb", "nbe",
        "nc", "ne", "ng", "nge", "nl", "nle", "no", "np", "ns", "nz", "o", "p", "pe",
        "po", "s", "z"]


@dataclass(frozen=True)
class Spec:
    roles: dict                 # operand count -> tuple of roles
    iuse: tuple = ()            # implicit reads (canonical 64-bit names)
    idef: tuple = ()            # implicit writes
    kind: str = "normal"        # normal | jmp | jcc | ret | call | push | pop | nop


TABLE: dict[str, Spec] = {}


def _add(names, spec):
    for n in names.split():
        TABLE[n] = spec


W_R = {2: ("w", "r")}
RW_R = {2: ("rw", "r")}
R_R = {2: ("r", "r")}
RW = {1: ("rw",)}

_add("mov movzx movsx movsxd lea", Spec(W_R))
_add("add sub and or xor adc sbb", Spec(RW_R))
_add("cmp test", Spec(R_R))
_add("inc dec neg not bswap", Spec(RW))
_add("imul", Spec({1: ("r",), 2: ("rw", "r"), 3: ("w", "r", "r")}, ("rax",), ("rax", "rdx")))
_add("mul", Spec({1: ("r",)}, ("rax",), ("rax", "rdx")))
_add("div idiv", Spec({1: ("r",)}, ("rax", "rdx"), ("rax", "rdx")))
_add("cqo cdq cwd", Spec({0: ()}, ("rax",), ("rdx",)))
_add("cdqe cwde cbw", Spec({0: ()}, ("rax",), ("rax",)))
_add("shl shr sar sal rol ror rcl rcr", Spec({1: ("rw",), 2: ("rw", "r")}))
_add("shld shrd", Spec({3: ("rw", "r", "r")}))
_add(" ".join("cmov" + c for c in COND), Spec(RW_R))
_add(" ".join("set" + c for c in COND), Spec({1: ("w",)}))
_add("xchg xadd", Spec({2: ("rw", "rw")}))
_add("cmpxchg", Spec(RW_R, ("rax",), ("rax",)))
_add("bt", Spec(R_R))
_add("bts btr btc bsf bsr", Spec(RW_R))
_add("tzcnt lzcnt popcnt blsr blsi blsmsk", Spec(W_R))
_add("andn bextr pdep pext shlx shrx sarx rorx bzhi", Spec({3: ("w", "r", "r")}))
_add("nop int3 ud2 hlt pause cld std clc stc cmc lfence mfence sfence endbr64",
     Spec({0: (), 1: ("r",)}))
_add("align alignb", Spec({1: ("r",), 2: ("r", "r")}, kind="nop"))
_add("push", Spec({1: ("r",)}, kind="push"))
_add("pop", Spec({1: ("w",)}, kind="pop"))
_add("pushf pushfq", Spec({0: ()}, kind="push"))
_add("popf popfq", Spec({0: ()}, kind="pop"))
_add("jmp", Spec({1: ("r",)}, kind="jmp"))
_add(" ".join("j" + c for c in COND) + " jrcxz jecxz", Spec({1: ("r",)}, kind="jcc"))
_add("loop loope loopne loopz loopnz", Spec({1: ("r",)}, ("rcx",), ("rcx",), kind="jcc"))
_add("call", Spec({1: ("r",)}, kind="call"))
_add("ret retn", Spec({0: (), 1: ("r",)}, kind="ret"))
_add("syscall", Spec({0: ()}, ("rax", "rdi", "rsi", "rdx", "r10", "r8", "r9"),
                     ("rax", "rcx", "r11")))
_add("cpuid", Spec({0: ()}, ("rax", "rcx"), ("rax", "rbx", "rcx", "rdx")))
_add("rdtsc", Spec({0: ()}, (), ("rax", "rdx")))
_add("rdtscp", Spec({0: ()}, (), ("rax", "rdx", "rcx")))
_add("lahf", Spec({0: ()}, ("rax",), ("rax",)))
_add("sahf", Spec({0: ()}, ("rax",), ()))
_add("xlatb", Spec({0: ()}, ("rbx", "rax"), ("rax",)))

# String instructions (no operands), with and without rep prefixes.
for sfx in "bwdq":
    _add(f"movs{sfx}", Spec({0: ()}, ("rsi", "rdi"), ("rsi", "rdi")))
    _add(f"stos{sfx}", Spec({0: ()}, ("rdi", "rax"), ("rdi",)))
    _add(f"lods{sfx}", Spec({0: ()}, ("rsi", "rax"), ("rsi", "rax")))
    _add(f"scas{sfx}", Spec({0: ()}, ("rdi", "rax"), ("rdi",)))
    _add(f"cmps{sfx}", Spec({0: ()}, ("rsi", "rdi"), ("rsi", "rdi")))


def lookup(mnemonic: str, nops: int):
    """Return (roles, iuse, idef, kind) or None for an unknown instruction."""
    prefix = None
    m = mnemonic
    if " " in m:
        prefix, m = m.split(" ", 1)
        if prefix == "lock":
            prefix = None
    spec = TABLE.get(m)
    if spec is None or nops not in spec.roles:
        return None
    iuse, idef = tuple(spec.iuse), tuple(spec.idef)
    if m == "imul" and nops != 1:   # only one-operand imul uses rdx:rax
        iuse, idef = (), ()
    if prefix:  # rep / repe / repne: also uses and updates rcx
        iuse += ("rcx",)
        idef += ("rcx",)
    return spec.roles[nops], iuse, idef, spec.kind


VARARGS_LIBC = {"printf", "fprintf", "sprintf", "snprintf", "dprintf", "scanf", "fscanf",
                "sscanf", "asprintf", "err", "errx", "warn", "warnx", "syslog", "execl",
                "execlp", "open", "fcntl", "ioctl"}
