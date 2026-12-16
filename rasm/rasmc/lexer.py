"""Line-level lexing of NASM source: label / mnemonic / operands / comment, plus an
operand tokenizer that preserves the original text so operands can be rewritten
in place."""

import re
from dataclasses import dataclass, field

IDENT_START = "A-Za-z_.?@$"
IDENT_CHARS = "A-Za-z0-9_.?@$#~"
IDENT_RE = re.compile(rf"[{IDENT_START}][{IDENT_CHARS}]*")
LABEL_RE = re.compile(rf"\s*([{IDENT_START}][{IDENT_CHARS}]*)\s*:(?!:)")
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

PREFIXES = {"rep", "repe", "repz", "repne", "repnz", "lock"}
DATA_DIRECTIVES = {"db", "dw", "dd", "dq", "dt", "do", "dy", "dz",
                   "resb", "resw", "resd", "resq", "rest", "reso", "resy", "resz",
                   "incbin", "times", "equ"}


@dataclass
class Line:
    num: int                 # 1-based source line number
    raw: str                 # full text, no newline
    label: str | None = None
    code: str = ""           # instruction text (no label, no comment), stripped
    code_col: int = 0        # column where `code` starts in raw
    comment: str = ""        # includes the leading ';'
    mnemonic: str | None = None   # lower case; prefix joined ("rep stosb")
    ops_text: str = ""       # operand text, stripped
    ops_col: int = 0         # column where ops_text starts in raw
    operands: list = field(default_factory=list)   # [(text, col)]

    @property
    def is_blank(self):
        return self.label is None and not self.code


def split_comment(text: str) -> tuple[str, str]:
    """Split off a ';' comment, honouring '...', "..." and `...` strings."""
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if quote == "`" and c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "'\"`":
            quote = c
        elif c == ";":
            return text[:i], text[i:]
        i += 1
    return text, ""


def split_operands(text: str, base_col: int = 0) -> list[tuple[str, int]]:
    """Split on top-level commas (outside brackets, parens and strings).
    Returns [(stripped_text, column_of_stripped_text)]."""
    out = []
    depth = 0
    quote = None
    start = 0
    i = 0

    def push(s, e):
        seg = text[s:e]
        lead = len(seg) - len(seg.lstrip())
        out.append((seg.strip(), base_col + s + lead))

    while i < len(text):
        c = text[i]
        if quote:
            if quote == "`" and c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "'\"`":
            quote = c
        elif c in "[(":
            depth += 1
        elif c in "])":
            depth -= 1
        elif c == "," and depth == 0:
            push(start, i)
            start = i + 1
        i += 1
    if text.strip() or out:
        push(start, len(text))
    return out


def parse_line(num: int, raw: str) -> Line:
    raw = raw.rstrip("\r\n")
    line = Line(num=num, raw=raw)
    body, line.comment = split_comment(raw)
    pos = 0
    m = LABEL_RE.match(body)
    if m and not body.lstrip().startswith("%"):
        line.label = m.group(1)
        pos = m.end()
    rest = body[pos:]
    stripped = rest.strip()
    if not stripped:
        return line
    line.code = stripped
    line.code_col = pos + (len(rest) - len(rest.lstrip()))
    # mnemonic (with prefixes joined)
    words = re.match(r"(\S+)", stripped)
    first = words.group(1)
    mn_end = len(first)
    mnemonic = first.lower()
    if mnemonic in PREFIXES:
        m2 = re.match(r"\s+(\S+)", stripped[mn_end:])
        if m2:
            mnemonic = mnemonic + " " + m2.group(1).lower()
            mn_end += m2.end()
    line.mnemonic = mnemonic
    ops = stripped[mn_end:]
    lead = len(ops) - len(ops.lstrip())
    line.ops_text = ops.strip()
    line.ops_col = line.code_col + mn_end + lead
    line.operands = split_operands(line.ops_text, line.ops_col) if line.ops_text else []
    # A bare `.label` on its own line (no colon) is still a label in NASM.
    if line.label is None and not line.operands and mnemonic.startswith(".") \
            and IDENT_RE.fullmatch(first):
        line.label = first
        line.code = ""
        line.mnemonic = None
    return line


def data_label(line: Line) -> str | None:
    """A label defined without a colon: `name db 1`, `NAME equ 3`."""
    if line.label is None and line.mnemonic and line.operands:
        m = re.match(rf"([{IDENT_START}][{IDENT_CHARS}]*)\s+(\S+)", line.code)
        if m and m.group(2).lower() in DATA_DIRECTIVES:
            return m.group(1)
    return None


# ---------------------------------------------------------------- tokenizer

@dataclass
class Tok:
    kind: str    # ident | num | str | ws | punct
    text: str
    start: int   # offset into the tokenized text
    depth: int   # bracket depth at this token ([...] nesting)


def tokenize(text: str) -> list[Tok]:
    toks = []
    i = 0
    depth = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            j = i
            while j < n and text[j].isspace():
                j += 1
            toks.append(Tok("ws", text[i:j], i, depth))
            i = j
        elif c in "'\"`":
            j = i + 1
            while j < n and text[j] != c:
                if c == "`" and text[j] == "\\":
                    j += 1
                j += 1
            j = min(j + 1, n)
            toks.append(Tok("str", text[i:j], i, depth))
            i = j
        elif c.isdigit():
            m = re.compile(r"[0-9][0-9A-Za-z_.]*").match(text, i)
            toks.append(Tok("num", m.group(0), i, depth))
            i = m.end()
        elif re.match(rf"[{IDENT_START}]", c):
            m = IDENT_RE.match(text, i)
            toks.append(Tok("ident", m.group(0), i, depth))
            i = m.end()
        else:
            if c == "[":
                toks.append(Tok("punct", c, i, depth))
                depth += 1
            elif c == "]":
                depth -= 1
                toks.append(Tok("punct", c, i, depth))
            else:
                toks.append(Tok("punct", c, i, depth))
            i += 1
    return toks


def parse_int(text: str) -> int | None:
    """Parse a NASM integer literal (decimal, 0x, 0b, 0o, h/b/o/q suffix, char)."""
    t = text.strip().replace("_", "")
    neg = False
    if t.startswith("-"):
        neg, t = True, t[1:].strip()
    v = None
    try:
        tl = t.lower()
        if len(t) >= 3 and t[0] == t[-1] and t[0] in "'\"`" and len(t) <= 10:
            body = t[1:-1]
            if body and "\\" not in body:
                v = int.from_bytes(body.encode("latin-1"), "little")
        elif tl.startswith(("0x", "0h")):
            v = int(tl[2:], 16)
        elif tl.startswith(("0b", "0y")):
            v = int(tl[2:], 2)
        elif tl.startswith(("0o", "0q")):
            v = int(tl[2:], 8)
        elif tl.startswith("0d"):
            v = int(tl[2:], 10)
        elif tl.endswith("h") and tl[0].isdigit():
            v = int(tl[:-1], 16)
        elif (tl.endswith("b") or tl.endswith("y")) and re.fullmatch(r"[01]+[by]", tl):
            v = int(tl[:-1], 2)
        elif tl.endswith(("o", "q")) and re.fullmatch(r"[0-7]+[oq]", tl):
            v = int(tl[:-1], 8)
        elif re.fullmatch(r"[0-9]+d?", tl):
            v = int(tl.rstrip("d"), 10)
    except ValueError:
        v = None
    if v is None:
        return None
    return -v if neg else v
