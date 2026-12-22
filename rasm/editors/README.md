# Syntax highlighting for .rasm

`rasm-syntax/` is a TextMate grammar packaged as a VS Code extension. CLion
and other JetBrains IDEs, VS Code, and other editors that read TextMate
grammars can all load it.

It highlights everything NASM has (mnemonics, registers, labels, directives,
numbers, strings, comments), plus the rasm parts: `proc`/`endproc`, `export`,
`preserves all`, `extern C` signatures and types, `var` and `stack`
declarations, register pins (`@ rcx`), views (`x.d`), `call f(...) -> dst`
and `return`.

## CLion (or any JetBrains IDE)

1. **Settings → Editor → TextMate Bundles → +**, then choose the folder
   `rasm/editors/rasm-syntax`.
2. If `*.rasm` was ever added to another file type, remove it there
   (**Settings → Editor → File Types**). Otherwise that type claims the
   files and the bundle never applies. After the bundle is added, `.rasm`
   files show as "Files supported via TextMate bundles".
3. Optional: adjust colours under **Settings → Editor → Color Scheme →
   TextMate**.

Breakpoints: CLion only offers the gutter in file types it treats as
debuggable source, which excludes TextMate files. If you would rather click
breakpoints than have rasm highlighting, give `*.rasm` to CLion's assembly
file type instead. See "Breakpoints in CLion" in `../README.md`.

CLion reads the bundle from that folder. After regenerating the grammar,
remove and re-add the bundle (or restart CLion) to pick up the change.

## VS Code

```sh
ln -s "$PWD/rasm/editors/rasm-syntax" ~/.vscode/extensions/rasm-syntax
```

Then run **Developer: Reload Window**. This also gives `;` comment toggling
and bracket matching.

## Regenerating

The grammar is generated from rasm's own tables (registers, types, data
directives), so it stays in step with the language:

```sh
make -C rasm grammar        # or: python3 rasm/editors/gen_grammar.py
```

Don't edit `rasm.tmLanguage.json` by hand. A test fails if it is out of date.
