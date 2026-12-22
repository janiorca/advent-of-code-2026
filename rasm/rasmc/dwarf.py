"""rasm's own DWARF debug information, emitted as NASM data.

NASM's `-g -F dwarf` only produces a line table for the generated file. rasm
knows much more (which register holds which variable at every line, where the
stack pointer moves), so it writes the debug sections itself:

  .debug_line    line table pointing at the .rasm source
  .debug_info    one compile unit; a subprogram per proc, with its
                 parameters and variables (register location lists) and
                 stack locals (frame-relative)
  .debug_abbrev  the abbreviations used above
  .debug_loc     location lists: variable -> register, per address range
  .debug_frame   call frame information, so backtraces and outer frames work

Addresses are labels in the code (`..@rasm_*`), relocated by the assembler
and linker. Output built this way must be assembled WITHOUT nasm -g.
"""

import os

from .compile import Mark, ProcResult
from .lexer import DATA_DIRECTIVES, data_label, parse_line

DWREG = {"rax": 0, "rdx": 1, "rcx": 2, "rbx": 3, "rsi": 4, "rdi": 5, "rbp": 6, "rsp": 7,
         "r8": 8, "r9": 9, "r10": 10, "r11": 11, "r12": 12, "r13": 13, "r14": 14, "r15": 15}
RIP = 16
NON_CODE = DATA_DIRECTIVES | {"global", "extern", "default", "bits", "section", "segment",
                              "common", "static", "cpu", "org", "absolute", "struc",
                              "endstruc", "istruc", "iend", "at", "align", "alignb"}

# tags, attributes, forms, encodings
TAG = dict(compile_unit=0x11, subprogram=0x2e, formal_parameter=0x05, variable=0x34,
           base_type=0x24, pointer_type=0x0f, array_type=0x01, subrange_type=0x21)
AT = dict(producer=0x25, language=0x13, name=0x03, comp_dir=0x1b, low_pc=0x11, high_pc=0x12,
          stmt_list=0x10, external=0x3f, decl_file=0x3a, decl_line=0x3b, frame_base=0x40,
          type=0x49, location=0x02, encoding=0x3e, byte_size=0x0b, upper_bound=0x2f)
FORM = dict(addr=0x01, data1=0x0b, data2=0x05, data4=0x06, string=0x08, flag_present=0x19,
            sec_offset=0x17, exprloc=0x18, ref4=0x13)
DW_LANG_C99 = 0x000c
BASE_TYPES = {  # rasm type -> (C name, encoding, size)
    "i8": ("signed char", 0x06, 1), "u8": ("unsigned char", 0x08, 1),
    "i16": ("short", 0x05, 2), "u16": ("unsigned short", 0x07, 2),
    "i32": ("int", 0x05, 4), "u32": ("unsigned int", 0x07, 4),
    "i64": ("long", 0x05, 8), "u64": ("unsigned long", 0x07, 8),
}

ABBREVS = [  # code, tag, children, [(attr, form)]
    (1, "compile_unit", True, [("producer", "string"), ("language", "data2"), ("name", "string"),
                               ("comp_dir", "string"), ("low_pc", "addr"), ("high_pc", "addr"),
                               ("stmt_list", "sec_offset")]),
    (2, "subprogram", True, [("name", "string"), ("external", "flag_present"), ("low_pc", "addr"),
                             ("high_pc", "addr"), ("frame_base", "exprloc"),
                             ("decl_file", "data1"), ("decl_line", "data4")]),
    (3, "subprogram", True, [("name", "string"), ("low_pc", "addr"), ("high_pc", "addr"),
                             ("frame_base", "exprloc"), ("decl_file", "data1"),
                             ("decl_line", "data4")]),
    (4, "formal_parameter", False, [("name", "string"), ("decl_file", "data1"),
                                    ("decl_line", "data4"), ("type", "ref4"),
                                    ("location", "sec_offset")]),
    (5, "variable", False, [("name", "string"), ("decl_file", "data1"), ("decl_line", "data4"),
                            ("type", "ref4"), ("location", "sec_offset")]),
    (6, "base_type", False, [("name", "string"), ("encoding", "data1"), ("byte_size", "data1")]),
    (7, "pointer_type", False, [("byte_size", "data1")]),
    (8, "array_type", True, [("type", "ref4")]),
    (9, "subrange_type", False, [("upper_bound", "data4")]),
    (10, "variable", False, [("name", "string"), ("decl_file", "data1"), ("decl_line", "data4"),
                             ("type", "ref4"), ("location", "exprloc")]),
]


def uleb(n: int) -> list[int]:
    out = []
    while True:
        b = n & 0x7f
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return out


def sleb(n: int) -> list[int]:
    out = []
    while True:
        b = n & 0x7f
        n >>= 7
        done = (n == 0 and not b & 0x40) or (n == -1 and b & 0x40)
        out.append(b | (0 if done else 0x80))
        if done:
            return out


def nasm_str(s: str) -> str:
    return "`" + s.replace("\\", "\\\\").replace("`", "\\`") + "`"


class Writer:
    """Accumulates the text of one section."""

    def __init__(self, name):
        self.lines = [f"section {name} noalloc noexec nowrite progbits align=1"]

    def label(self, name):
        self.lines.append(f"{name}:")

    def db(self, *vals):
        if vals:
            self.lines.append("    db " + ", ".join(str(v) for v in vals))

    def bytes(self, seq):
        self.db(*seq)

    def dw(self, v):
        self.lines.append(f"    dw {v}")

    def dd(self, v):
        self.lines.append(f"    dd {v}")

    def dq(self, v):
        self.lines.append(f"    dq {v}")

    def string(self, s):
        self.lines.append(f"    db {nasm_str(s)}, 0" if s else "    db 0")


def is_code(text: str) -> bool:
    ln = parse_line(0, text)
    mn = ln.mnemonic
    if mn is None or mn.startswith("%") or ln.code.startswith("["):
        return False
    if mn in NON_CODE or data_label(ln):
        return False
    return True


def add_debug_info(items, results: list[ProcResult], file: str, comp_dir: str | None = None):
    """Insert address labels into `items` [(text | Mark, src)] and append the
    debug sections. Returns plain [(text, src)]."""
    comp_dir = comp_dir or os.getcwd()
    procs = {r.name: r for r in results}
    out = [("section .text", None), ("..@rasm_text_lo:", None)]
    rows = []                 # (label, src, proc or None)
    marks = {}                # proc -> [(label, Mark)]
    section = ".text"
    last_src = None
    cur_proc = None
    n = 0

    def new_label():
        nonlocal n
        n += 1
        return f"..@rasm_{n}"

    for text, src in items:
        if isinstance(text, Mark):
            lab = new_label()
            out.append((f"{lab}:", src))
            marks.setdefault(text.proc, []).append((lab, text))
            if text.kind == "proc_begin":
                cur_proc = text.proc
            elif text.kind == "proc_end":
                cur_proc = None
                last_src = None
            continue
        ln = parse_line(0, text)
        if ln.mnemonic in ("section", "segment") and ln.operands:
            section = ln.operands[0][0].split()[0].lower()
            last_src = None
        elif src is not None and section.startswith(".text") and is_code(text) and src != last_src:
            lab = new_label()
            out.append((f"{lab}:", src))
            rows.append((lab, src, cur_proc))
            last_src = src
        out.append((text, src))
    out.append(("", None))
    out.append(("; rasm debug information (DWARF 4); assemble without nasm -g", None))
    out.append(("section .text", None))
    out.append(("..@rasm_text_hi:", None))

    sections = _sections(rows, marks, procs, file, comp_dir)
    for w in sections:
        out.append(("", None))
        out += [(t, None) for t in w.lines]
    return out


def _sections(rows, marks, procs, file, comp_dir):
    abbrev, info, line, loc, frame = (Writer(".debug_abbrev"), Writer(".debug_info"),
                                      Writer(".debug_line"), Writer(".debug_loc"),
                                      Writer(".debug_frame"))
    # ---- .debug_abbrev
    abbrev.label("..@rasm_abbrev")
    for code, tag, children, attrs in ABBREVS:
        seq = uleb(code) + uleb(TAG[tag]) + [1 if children else 0]
        for a, f in attrs:
            seq += uleb(AT[a]) + uleb(FORM[f])
        abbrev.bytes(seq + [0, 0])
    abbrev.db(0)

    # ---- .debug_line
    line.label("..@rasm_line")
    line.dd("..@rasm_line_end - ..@rasm_line_ver")
    line.label("..@rasm_line_ver")
    line.dw(4)
    line.dd("..@rasm_line_prog - ..@rasm_line_hdr")
    line.label("..@rasm_line_hdr")
    line.db(1, 1, 1, 0xfb, 14, 13)               # min_inst, max_ops, is_stmt, line_base -5, range, opcode_base
    line.db(0, 1, 1, 1, 1, 0, 0, 0, 1, 0, 0, 1)  # standard opcode lengths
    line.db(0)                                   # no include directories
    line.string(file)
    line.db(0, 0, 0)                             # dir 0 (comp_dir), mtime, length
    line.db(0)                                   # end of file names
    line.label("..@rasm_line_prog")
    cur = 1
    body_started = set()
    for lab, src, proc in rows:
        line.db(0, 9, 2)                         # DW_LNE_set_address
        line.dq(lab)
        if src != cur:
            line.bytes([3] + sleb(src - cur))     # DW_LNS_advance_line
            cur = src
        if proc and proc not in body_started and src != procs[proc].line:
            body_started.add(proc)
            line.db(10)                          # DW_LNS_set_prologue_end
        line.db(1)                               # DW_LNS_copy
    line.db(0, 9, 2)
    line.dq("..@rasm_text_hi")
    line.db(0, 1, 1)                             # DW_LNE_end_sequence
    line.label("..@rasm_line_end")

    # ---- .debug_loc: one list per variable
    loc.label("..@rasm_loc")
    nloc = 0
    proc_rows = {}
    for lab, src, proc in rows:
        if proc:
            proc_rows.setdefault(proc, []).append((lab, src))

    def ranges_for(r: ProcResult):
        """var -> [(start label, end label, reg)] with adjacent ranges merged."""
        prow = proc_rows.get(r.name, [])
        end = next(lab for lab, m in marks[r.name] if m.kind == "proc_end")
        out = {}
        for k, (lab, src) in enumerate(prow):
            nxt = prow[k + 1][0] if k + 1 < len(prow) else end
            for v, reg, _ in r.debug.get(src, []):
                lst = out.setdefault(v, [])
                if lst and lst[-1][1] == lab and lst[-1][2] == reg:
                    lst[-1] = (lst[-1][0], nxt, reg)
                else:
                    lst.append((lab, nxt, reg))
        return out

    var_locs = {}
    for name, r in procs.items():
        for v, ranges in ranges_for(r).items():
            nloc += 1
            lab = f"..@rasm_loc_{nloc}"
            var_locs[(name, v)] = lab
            loc.label(lab)
            loc.dq("-1")                          # base address selection entry: base 0
            loc.dq(0)
            for a, b, reg in ranges:
                loc.dq(a)
                loc.dq(b)
                loc.dw(1)
                loc.db(0x50 + DWREG[reg])         # DW_OP_reg<n>
            loc.dq(0)
            loc.dq(0)

    # ---- .debug_info
    info.label("..@rasm_cu")
    info.dd("..@rasm_cu_end - ..@rasm_cu_ver")
    info.label("..@rasm_cu_ver")
    info.dw(4)
    info.dd("..@rasm_abbrev")
    info.db(8)
    info.db(1)
    info.string("rasm")
    info.dw(DW_LANG_C99)
    info.string(file)
    info.string(comp_dir)
    info.dq("..@rasm_text_lo")
    info.dq("..@rasm_text_hi")
    info.dd("..@rasm_line")

    type_label = {}

    def type_ref(t):
        type_label.setdefault(t, "..@rasm_type_" + t.replace("[", "_").replace("]", ""))
        return f"{type_label[t]} - ..@rasm_cu"

    for name, r in procs.items():
        begin = next(lab for lab, m in marks[name] if m.kind == "proc_begin")
        end = next(lab for lab, m in marks[name] if m.kind == "proc_end")
        info.db(2 if r.export else 3)
        info.string(name)
        info.dq(begin)
        info.dq(end)
        info.db(1, 0x9c)                          # frame base: DW_OP_call_frame_cfa
        info.db(1)
        info.dd(r.line)
        for v in r.vars:
            if (name, v) not in var_locs:
                continue
            info.db(4 if v in r.params else 5)
            info.string(v)
            info.db(1)
            info.dd(r.line)
            info.dd(type_ref(r.types[v]))
            info.dd(var_locs[(name, v)])
        for s, off in r.layout.items():           # stack locals: CFA-relative, fixed
            info.db(10)
            info.string(s)
            info.db(1)
            info.dd(r.line)
            size = r.stack_sizes[s]
            info.dd(type_ref(f"u64[{size // 8}]" if size % 8 == 0 else f"u8[{size}]"))
            expr = [0x91] + sleb(off - r.cfa_base)   # DW_OP_fbreg
            info.bytes(uleb(len(expr)) + expr)
        info.db(0)                                # end of subprogram children

    for t in list(type_label):
        if "[" in t:
            type_ref(t.split("[")[0])            # element type of stack arrays
    for t, lab in type_label.items():
        info.label(lab)
        if t == "ptr":
            info.db(7, 8)
        elif "[" in t:
            elem, count = t[:-1].split("[")
            info.db(8)
            info.dd(type_ref(elem))
            info.db(9)
            info.dd(int(count) - 1)
            info.db(0)
        else:
            cname, enc, size = BASE_TYPES[t]
            info.db(6)
            info.string(cname)
            info.db(enc, size)
    info.db(0)                                    # end of compile unit children
    info.label("..@rasm_cu_end")

    # ---- .debug_frame
    frame.label("..@rasm_cie")
    frame.dd("..@rasm_cie_end - ..@rasm_cie_id")
    frame.label("..@rasm_cie_id")
    frame.dd("0xffffffff")
    frame.db(1, 0)                                # version 1, no augmentation
    frame.bytes(uleb(1) + sleb(-8) + [RIP])       # code align, data align, return register
    frame.db(0x0c, DWREG["rsp"], 8)               # DW_CFA_def_cfa rsp+8
    frame.db(0x80 | RIP, 1)                       # DW_CFA_offset rip, cfa-8
    frame.lines.append("    align 8, db 0")
    frame.label("..@rasm_cie_end")
    for name in procs:
        ms = marks[name]
        begin = next(lab for lab, m in ms if m.kind == "proc_begin")
        end = next(lab for lab, m in ms if m.kind == "proc_end")
        fl = f"..@rasm_fde_{name}"
        frame.label(fl)
        frame.dd(f"{fl}_end - {fl}_cie")
        frame.label(f"{fl}_cie")
        frame.dd("..@rasm_cie")
        frame.dq(begin)
        frame.dq(f"{end} - {begin}")
        for lab, m in ms:
            if m.kind not in ("cfa", "save", "restore"):
                continue
            frame.db(0x01)                        # DW_CFA_set_loc
            frame.dq(lab)
            frame.bytes([0x0e] + uleb(m.cfa))     # DW_CFA_def_cfa_offset
            if m.kind == "save":
                frame.bytes([0x80 | DWREG[m.reg]] + uleb(m.cfa // 8))   # saved at CFA - cfa
            elif m.kind == "restore":
                frame.db(0xc0 | DWREG[m.reg])     # DW_CFA_restore
        frame.lines.append("    align 8, db 0")
        frame.label(f"{fl}_end")

    return [abbrev, info, line, loc, frame]
