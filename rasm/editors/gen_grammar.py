#!/usr/bin/env python3
"""Generate the TextMate grammar for .rasm files from rasm's own tables
(registers, types, data directives), so highlighting stays in step with the
language. Writes rasm-syntax/syntaxes/rasm.tmLanguage.json next to this script.

    python3 rasm/editors/gen_grammar.py          # regenerate
    python3 rasm/editors/gen_grammar.py --check  # exit 1 if the file is stale
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from rasmc import abi, lexer, regs  # noqa: E402

OUT = os.path.join(HERE, "rasm-syntax", "syntaxes", "rasm.tmLanguage.json")

IDENT = r"[A-Za-z_.?@$][A-Za-z0-9_.?@$#~]*"
NAME = r"[A-Za-z_][A-Za-z0-9_]*"
NASM_DIRECTIVES = ["section", "segment", "global", "extern", "default", "bits", "common",
                   "static", "cpu", "org", "align", "alignb", "absolute", "struc", "endstruc",
                   "istruc", "iend", "at"]


def alt(words):
    """Longest-first alternation so 'r8d' wins over 'r8'."""
    return "|".join(sorted(set(words), key=lambda w: (-len(w), w)))


def grammar() -> dict:
    registers = alt(regs.LOOKUP)
    types = alt(list(abi.TYPES) + sorted(abi.RET_ONLY))
    sizes = alt(regs.SIZE_KEYWORDS)
    data = alt(lexer.DATA_DIRECTIVES)
    nasm_dirs = alt(NASM_DIRECTIVES)
    prefixes = alt(lexer.PREFIXES)

    def decl_item(scope):   # name [: type] [@ reg]
        return {
        "match": rf"\b({NAME})\s*(?:(:)\s*(\w+))?\s*(?:(@)\s*(\w+))?",
        "captures": {
            "1": {"name": scope},
            "2": {"name": "punctuation.separator.type.rasm"},
            "3": {"patterns": [{"include": "#type"}]},
            "4": {"name": "keyword.operator.pin.rasm"},
            "5": {"patterns": [{"include": "#register"}]},
        },
        }

    repo = {
        "comment": {"match": r";.*$", "name": "comment.line.semicolon.rasm"},
        "string": {"patterns": [
            {"match": r"'[^']*'", "name": "string.quoted.single.rasm"},
            {"match": r'"[^"]*"', "name": "string.quoted.double.rasm"},
            {"match": r"`(?:[^`\\]|\\.)*`", "name": "string.quoted.other.backtick.rasm"},
        ]},
        "number": {"patterns": [
            {"match": r"\b(?i:0[xh][0-9a-f_]+|[0-9][0-9a-f_]*h|0[by][01_]+|[01_]+[by]|0[oq][0-7_]+|[0-7_]+[oq]|0d[0-9_]+|[0-9][0-9_]*d?)\b",
             "name": "constant.numeric.rasm"},
        ]},
        "type": {"match": rf"\b(?:{types})\b", "name": "storage.type.rasm"},
        "register": {"match": rf"(?<![\w.$@?#~])(?i:{registers})(?![\w.$@?#~])",
                     "name": "variable.language.register.rasm"},
        "view": {   # x.b / x.w / x.d / x.q
            "match": rf"(?<![\w.$@?#~])({NAME})(\.[bwdq])(?![\w.$@?#~])",
            "captures": {"1": {"name": "variable.other.rasm"},
                         "2": {"name": "storage.modifier.view.rasm"}},
        },
        "operand-keyword": {
            "match": rf"\b(?i:{sizes}|strict|near|far|short|rel|abs|wrt)\b|\.\.(?:plt|got|gotpc|gotoff|sym|tlsie)\b",
            "name": "storage.modifier.rasm",
        },
        "local-label-ref": {"match": r"(?<![\w.$@?#~])\.[A-Za-z_][\w.?@$#~]*",
                            "name": "entity.name.label.local.rasm"},
        "operator": {"patterns": [
            {"match": r"->", "name": "keyword.operator.arrow.rasm"},
            {"match": r"&(?=\s*\[)", "name": "keyword.operator.address.rasm"},
            {"match": r"[+\-*/%|^~<>]", "name": "keyword.operator.arithmetic.rasm"},
            {"match": r"[\[\]]", "name": "punctuation.definition.memory.rasm"},
        ]},
        "operands": {"patterns": [
            {"include": "#comment"}, {"include": "#string"}, {"include": "#register"},
            {"include": "#view"}, {"include": "#operand-keyword"}, {"include": "#number"},
            {"include": "#local-label-ref"}, {"include": "#operator"},
        ]},
    }

    patterns = [
        {"include": "#comment"},
        # proc header: [export] proc name(params) [-> type] [preserves all|abi]
        {"begin": rf"^\s*(?:(export)\s+)?(proc)\s+({NAME})\s*(\()",
         "beginCaptures": {"1": {"name": "storage.modifier.export.rasm"},
                           "2": {"name": "keyword.declaration.proc.rasm"},
                           "3": {"name": "entity.name.function.rasm"},
                           "4": {"name": "punctuation.definition.parameters.begin.rasm"}},
         "end": r"$",
         "name": "meta.proc.header.rasm",
         "patterns": [
             {"include": "#comment"},
             {"match": r"(\))\s*(?:(->)\s*(\w+))?",
              "captures": {"1": {"name": "punctuation.definition.parameters.end.rasm"},
                           "2": {"name": "keyword.operator.arrow.rasm"},
                           "3": {"patterns": [{"include": "#type"}]}}},
             {"match": r"\b(preserves)\s+(all|abi)\b",
              "captures": {"1": {"name": "storage.modifier.preserves.rasm"},
                           "2": {"name": "constant.language.rasm"}}},
             decl_item("variable.parameter.rasm"),
         ]},
        {"match": r"^\s*(endproc)\b", "captures": {"1": {"name": "keyword.declaration.proc.rasm"}}},
        # extern C name(types) -> type
        {"begin": rf"^\s*(extern)\s+(C)\s+({NAME})\s*(\()",
         "beginCaptures": {"1": {"name": "keyword.directive.rasm"},
                           "2": {"name": "storage.modifier.linkage.rasm"},
                           "3": {"name": "entity.name.function.rasm"},
                           "4": {"name": "punctuation.definition.parameters.begin.rasm"}},
         "end": r"$",
         "name": "meta.extern.rasm",
         "patterns": [
             {"include": "#comment"},
             {"match": r"\.\.\.", "name": "keyword.operator.varargs.rasm"},
             {"match": r"->", "name": "keyword.operator.arrow.rasm"},
             {"match": rf"\b({NAME})\s*(:)",
              "captures": {"1": {"name": "variable.parameter.rasm"},
                           "2": {"name": "punctuation.separator.type.rasm"}}},
             {"include": "#type"},
         ]},
        # var a: ptr, b, c @ rcx
        {"begin": r"^\s*(var)\b", "beginCaptures": {"1": {"name": "keyword.declaration.var.rasm"}},
         "end": r"$", "name": "meta.var.rasm",
         "patterns": [{"include": "#comment"}, decl_item("variable.other.declaration.rasm")]},
        # stack buf: 256 [align 16]
        {"begin": rf"^\s*(stack)\s+({NAME})\s*(:)",
         "beginCaptures": {"1": {"name": "keyword.declaration.stack.rasm"},
                           "2": {"name": "variable.other.stack.rasm"},
                           "3": {"name": "punctuation.separator.type.rasm"}},
         "end": r"$", "name": "meta.stack.rasm",
         "patterns": [{"include": "#comment"},
                      {"match": r"\balign\b", "name": "keyword.other.align.rasm"},
                      {"include": "#number"}, {"include": "#operator"}]},
        {"begin": r"^\s*(return)\b", "beginCaptures": {"1": {"name": "keyword.control.return.rasm"}},
         "end": r"$", "patterns": [{"include": "#operands"}]},
        # call target(args) -> dst
        {"begin": rf"^\s*(?:({IDENT})\s*(:)\s*)?(call)\s+({NAME})\s*(?=\()",
         "beginCaptures": {"1": {"name": "entity.name.label.rasm"},
                           "2": {"name": "punctuation.separator.label.rasm"},
                           "3": {"name": "keyword.control.call.rasm"},
                           "4": {"name": "entity.name.function.call.rasm"}},
         "end": r"$", "name": "meta.call.rasm", "patterns": [{"include": "#operands"}]},
        {"match": r"^\s*(%\s*\w+)", "captures": {"1": {"name": "keyword.control.directive.preprocessor.rasm"}}},
        # name equ 3 / name db 1 (label without a colon)
        {"begin": rf"^\s*({IDENT})\s+(?=(?i:{data})\b)",
         "beginCaptures": {"1": {"name": "entity.name.constant.rasm"}},
         "end": r"$",
         "patterns": [{"match": rf"\b(?i:{data})\b", "name": "keyword.directive.data.rasm"},
                      {"include": "#operands"}]},
        {"match": r"^\s*((?i:section|segment))\s+([^\s;]+)",
         "captures": {"1": {"name": "keyword.directive.rasm"},
                      "2": {"name": "entity.name.section.rasm"}}},
        # global main, default rel, ...
        {"begin": rf"^\s*(?:({IDENT})\s*(:)\s*)?((?i:{nasm_dirs}|{data}))\b",
         "beginCaptures": {"1": {"name": "entity.name.label.rasm"},
                           "2": {"name": "punctuation.separator.label.rasm"},
                           "3": {"name": "keyword.directive.rasm"}},
         "end": r"$", "patterns": [{"include": "#operands"}]},
        # [label:] [prefix] mnemonic operands
        {"begin": rf"^\s*(?:({IDENT})\s*(:)(?!:))?\s*(?:((?i:{prefixes}))\s+)?([A-Za-z][A-Za-z0-9]*)?(?=\s|;|$)",
         "beginCaptures": {"1": {"name": "entity.name.label.rasm"},
                           "2": {"name": "punctuation.separator.label.rasm"},
                           "3": {"name": "keyword.other.prefix.rasm"},
                           "4": {"name": "keyword.other.instruction.rasm"}},
         "end": r"$", "patterns": [{"include": "#operands"}]},
    ]

    return {
        "$schema": "https://raw.githubusercontent.com/martinring/tmlanguage/master/tmlanguage.json",
        "name": "rasm",
        "scopeName": "source.rasm",
        "fileTypes": ["rasm"],
        "comment": "Generated by rasm/editors/gen_grammar.py from rasm's tables. Do not edit by hand.",
        "patterns": patterns,
        "repository": repo,
    }


def render() -> str:
    return json.dumps(grammar(), indent=2) + "\n"


def main(argv):
    text = render()
    if "--check" in argv:
        current = open(OUT).read() if os.path.exists(OUT) else ""
        if current != text:
            print(f"{OUT} is out of date; run python3 {os.path.relpath(__file__)}", file=sys.stderr)
            return 1
        return 0
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        f.write(text)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
