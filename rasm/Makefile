# rasm: build the ported examples, run the tests.
# Usage:  make            build every examples/dayNN.rasm into build/dayNN
#         make run D=01   build, then run on ../inputs/day01_sample.txt
#         make test       unit, golden, execution and fuzz tests (pytest)
#         make fuzz       a longer fuzz run (N=2000 programs)
#         make lint       lint the hand-written ../dayNN.asm files
#         make grammar    regenerate the editor syntax highlighting grammar
RASM   := python3 rasm.py
AFLAGS := -f elf64 -g -F dwarf
D      ?= 01
N      ?= 2000
EXAMPLES := $(basename $(notdir $(wildcard examples/*.rasm)))

all: $(addprefix build/,$(EXAMPLES))

build/%.asm: examples/%.rasm $(wildcard rasmc/*.py)
	@mkdir -p build
	$(RASM) build $< -o $@

build/%: build/%.asm
	nasm -f elf64 $< -o $@.o      # rasm emits its own debug info: no -g
	gcc -g $@.o -o $@

run: build/day$(D)
	./build/day$(D) ../inputs/day$(D)_sample.txt

test:
	python3 -m pytest -q tests

fuzz:
	RASM_FUZZ=$(N) python3 -m pytest -q tests/test_fuzz.py -s

lint:
	-$(RASM) lint $(wildcard ../day??.asm)

grammar:
	python3 editors/gen_grammar.py

clean:
	rm -rf build

.PRECIOUS: build/%.asm
.PHONY: all run test fuzz lint grammar clean
