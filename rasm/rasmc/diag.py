"""Diagnostics: errors stop compilation, warnings and notes are collected."""

import sys
from dataclasses import dataclass, field


@dataclass
class Diag:
    level: str  # "error" | "warning" | "note"
    file: str
    line: int | None
    msg: str
    notes: list[str] = field(default_factory=list)

    def format(self, color: bool = False) -> str:
        loc = f"{self.file}:{self.line}" if self.line else self.file
        level = self.level
        if color:
            c = {"error": "31", "warning": "33", "note": "36"}[self.level]
            level = f"\x1b[1;{c}m{level}\x1b[0m"
        out = f"{loc}: {level}: {self.msg}"
        for n in self.notes:
            out += f"\n  {n}"
        return out


class RasmError(Exception):
    def __init__(self, diag: Diag):
        super().__init__(diag.format())
        self.diag = diag


class Reporter:
    def __init__(self, file: str):
        self.file = file
        self.diags: list[Diag] = []
        self._once: set = set()

    def error(self, line, msg, notes=None):
        raise RasmError(Diag("error", self.file, line, msg, notes or []))

    def warn(self, line, msg, notes=None, once_key=None):
        if once_key is not None:
            if once_key in self._once:
                return
            self._once.add(once_key)
        self.diags.append(Diag("warning", self.file, line, msg, notes or []))

    def note(self, line, msg, notes=None):
        self.diags.append(Diag("note", self.file, line, msg, notes or []))

    def warnings(self):
        return [d for d in self.diags if d.level == "warning"]

    def print(self, stream=sys.stderr, show_notes=True):
        color = stream.isatty()
        for d in sorted(self.diags, key=lambda d: (d.line or 0)):
            if d.level == "note" and not show_notes:
                continue
            print(d.format(color), file=stream)
