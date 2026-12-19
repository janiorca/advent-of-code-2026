"""The committed TextMate grammar must match what gen_grammar.py produces."""

import importlib.util
import json
import os

from conftest import ROOT

GEN = os.path.join(ROOT, "editors", "gen_grammar.py")


def load_gen():
    spec = importlib.util.spec_from_file_location("gen_grammar", GEN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_grammar_is_up_to_date():
    gen = load_gen()
    with open(gen.OUT) as f:
        assert f.read() == gen.render(), "run: make grammar"


def test_grammar_knows_every_type_and_register():
    g = json.loads(load_gen().render())
    types = g["repository"]["type"]["match"]
    regs_ = g["repository"]["register"]["match"]
    for t in ("i8", "u32", "ptr", "void", "noreturn"):
        assert t in types
    for r in ("rax", "r15d", "sil", "r8b", "ah"):
        assert r in regs_
