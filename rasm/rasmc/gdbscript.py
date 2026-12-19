"""Embedded gdb support: a Python script, stored in the binary's
.debug_gdb_scripts section, that knows which register holds which rasm
variable at every source line.

When gdb (or CLion, which drives gdb) stops in a .rasm file, the script:
  * sets a convenience variable $v_<name> for every live variable (dead ones
    become void), so they can be watched, e.g. in CLion's Watches;
  * provides the command `rasm-vars` to print them with their registers;
  * adds them as frame locals through a frame filter (`bt full`, and MI
    clients that enable frame filters).

gdb runs embedded scripts only from trusted locations:
    add-auto-load-safe-path /path/to/project      (in ~/.gdbinit)
"""

import json

SCRIPT = r'''
import os
import sys
import types
import gdb

_m = sys.modules.get("_rasm_gdb")
if _m is None:
    _m = types.ModuleType("_rasm_gdb")
    sys.modules["_rasm_gdb"] = _m
    _m.tables = {}
    _m.names = set()
    _TYPES = {"i8": "signed char", "u8": "unsigned char", "i16": "short",
              "u16": "unsigned short", "i32": "int", "u32": "unsigned int",
              "i64": "long", "u64": "unsigned long"}

    def _type(t):
        if t == "ptr":
            return gdb.lookup_type("void").pointer()
        return gdb.lookup_type(_TYPES[t])

    def _entries(frame):
        """[(name, location, type, gdb.Value)] for the variables live at the
        frame's line, or None outside rasm code."""
        try:
            sal = frame.find_sal()
        except gdb.error:
            return None
        if sal is None or sal.symtab is None:
            return None
        fn = sal.symtab.filename
        table = _m.tables.get(fn) or _m.tables.get(os.path.basename(fn))
        if table is None:
            return None
        line = str(sal.line)
        out = []
        for name, reg, typ in table["lines"].get(line, []):
            val = frame.read_register(reg).cast(_type(typ))
            out.append((name, reg, typ, val))
        depth = table["depths"].get(line)
        if depth is not None:
            proc = table["proc_of"].get(line)
            for name, off in table["stack"].get(proc, {}).items():
                addr = int(frame.read_register("rsp")) + off + depth
                val = gdb.Value(addr).cast(gdb.lookup_type("void").pointer())
                out.append((name, "rsp+%d" % (off + depth), "stack", val))
        return out

    def _on_stop(event):
        try:
            entries = _entries(gdb.newest_frame()) or []
        except gdb.error:
            entries = []
        now = set()
        for name, _, _, val in entries:
            gdb.set_convenience_variable("v_" + name, val)
            now.add(name)
        for name in _m.names - now:
            gdb.set_convenience_variable("v_" + name, None)
        _m.names = now

    gdb.events.stop.connect(_on_stop)

    class _RasmVars(gdb.Command):
        """Show the rasm variables live at the current line and their registers.
Each is also available as $v_<name> (void when not live)."""

        def __init__(self):
            super().__init__("rasm-vars", gdb.COMMAND_DATA)

        def invoke(self, arg, from_tty):
            frame = gdb.selected_frame()
            if frame.level() != 0:
                print("rasm-vars: only the innermost frame is reliable "
                      "(rasm emits no unwind information)")
                return
            entries = _entries(frame)
            if entries is None:
                print("rasm-vars: not stopped in rasm code")
                return
            if not entries:
                print("(no live variables here)")
            for name, loc, typ, val in entries:
                print("  %-12s %-7s %-5s %s" % (name, loc, typ, val.format_string()))

    _RasmVars()

    class _Sym:
        def __init__(self, name, val):
            self._name, self._val = name, val

        def symbol(self):
            return self._name

        def value(self):
            return self._val

    from gdb.FrameDecorator import FrameDecorator

    class _Decorator(FrameDecorator):
        def __init__(self, fobj, entries):
            super().__init__(fobj)
            self._entries = entries

        def frame_locals(self):
            return [_Sym(name, val) for name, _, _, val in self._entries]

    class _Filter:
        def __init__(self):
            self.name = "rasm-variables"
            self.priority = 100
            self.enabled = True
            gdb.frame_filters[self.name] = self

        def filter(self, it):
            for fd in it:
                frame = fd.inferior_frame()
                entries = _entries(frame) if frame.level() == 0 else None
                yield _Decorator(fd, entries) if entries else fd

    _Filter()

_t = json.loads(TABLE_JSON)
_m.tables[_t["file"]] = _t
_m.tables.setdefault(os.path.basename(_t["file"]), _t)
'''


def build_script(results, file: str) -> str:
    lines, depths, proc_of, stack = {}, {}, {}, {}
    for r in results:
        for src, entries in r.debug.items():
            lines[str(src)] = [list(e) for e in entries]
            proc_of[str(src)] = r.name
        for src, d in r.depths.items():
            depths[str(src)] = d
        if r.layout:
            stack[r.name] = dict(r.layout)
    table = {"file": file, "lines": lines, "depths": depths, "proc_of": proc_of, "stack": stack}
    data = json.dumps(json.dumps(table, separators=(",", ":")))
    return "import json\nTABLE_JSON = " + data + "\n" + SCRIPT


def _nasm_bytes(text: str) -> list[str]:
    """db lines for text, using backquoted strings (escapes for ` and \\)."""
    out = []
    for line in text.split("\n"):
        esc = line.replace("\\", "\\\\").replace("`", "\\`")
        out.append(f"    db `{esc}`, 10" if esc else "    db 10")
    return out


def section_lines(results, file: str) -> list[str]:
    """The .debug_gdb_scripts section: type 4 (inline Python), a name line,
    then the script text, NUL terminated."""
    script = build_script(results, file)
    out = ["", "; rasm: variable/register map for gdb (see rasm/README.md, Debugging)",
           "section .debug_gdb_scripts noalloc noexec nowrite progbits align=1",
           "    db 4",
           f"    db `gdb.inlined-script.rasm.{_safe(file)}`, 10"]
    out += _nasm_bytes(script)
    out.append("    db 0")
    return out


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
