"""x86-64 general purpose registers, their sub-register views and ABI register classes."""

# Canonical 64-bit names, in hardware encoding order.
GPR64 = ["rax", "rcx", "rdx", "rbx", "rsp", "rbp", "rsi", "rdi",
         "r8", "r9", "r10", "r11", "r12", "r13", "r14", "r15"]

_LEGACY = {
    "rax": ("eax", "ax", "al"),
    "rbx": ("ebx", "bx", "bl"),
    "rcx": ("ecx", "cx", "cl"),
    "rdx": ("edx", "dx", "dl"),
    "rsi": ("esi", "si", "sil"),
    "rdi": ("edi", "di", "dil"),
    "rbp": ("ebp", "bp", "bpl"),
    "rsp": ("esp", "sp", "spl"),
}

# VIEW[canon][width] -> register name
VIEW: dict[str, dict[int, str]] = {}
for _r in GPR64:
    if _r in _LEGACY:
        d, w, b = _LEGACY[_r]
    else:
        d, w, b = _r + "d", _r + "w", _r + "b"
    VIEW[_r] = {64: _r, 32: d, 16: w, 8: b}

# LOOKUP[name] -> (canon, width). High-byte registers map onto their parent.
LOOKUP: dict[str, tuple[str, int]] = {}
for _r, _views in VIEW.items():
    for _w, _n in _views.items():
        LOOKUP[_n] = (_r, _w)
for _i in range(8, 16):
    LOOKUP[f"r{_i}l"] = (f"r{_i}", 8)
for _h, _r in (("ah", "rax"), ("bh", "rbx"), ("ch", "rcx"), ("dh", "rdx")):
    LOOKUP[_h] = (_r, 8)
HIGH8 = {"ah", "bh", "ch", "dh"}


def lookup(name: str):
    """Return (canon, width) if name is a general purpose register, else None."""
    return LOOKUP.get(name.lower())


def view(canon: str, width: int) -> str:
    return VIEW[canon][width]


# System V AMD64 ABI
ARG_REGS = ["rdi", "rsi", "rdx", "rcx", "r8", "r9"]
CALLER_SAVED = ["rax", "rcx", "rdx", "rsi", "rdi", "r8", "r9", "r10", "r11"]
CALLEE_SAVED = ["rbx", "rbp", "r12", "r13", "r14", "r15"]

# Allocation order: free scratch registers first, then callee-saved ones.
ALLOC_CALLER = ["rax", "rcx", "rdx", "rsi", "rdi", "r8", "r9", "r10", "r11"]
ALLOC_CALLEE = ["rbx", "r12", "r13", "r14", "r15", "rbp"]
ALLOC_ORDER = ALLOC_CALLER + ALLOC_CALLEE

# Order in which saved registers are pushed in a prologue.
SAVE_ORDER = ["rbx", "rbp", "r12", "r13", "r14", "r15",
              "rcx", "rdx", "rsi", "rdi", "r8", "r9", "r10", "r11", "rax"]

SIZE_KEYWORDS = {"byte", "word", "dword", "qword", "tword", "oword", "yword", "zword"}
SIZE_OF_KEYWORD = {"byte": 8, "word": 16, "dword": 32, "qword": 64}
KEYWORD_OF_SIZE = {8: "byte", 16: "word", 32: "dword", 64: "qword"}
OPERAND_KEYWORDS = SIZE_KEYWORDS | {"strict", "near", "far", "short", "rel", "abs", "wrt", "nosplit", "to"}
