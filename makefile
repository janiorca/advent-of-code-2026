# Usage:  make day01         build day01 from day01.asm (or from day01.rasm via rasm/)
#         make run D=01      build, then run on inputs/day01_sample.txt
#         make debug D=01    build, then open in gdb with the input as argument
AFLAGS := -f elf64 -g -F dwarf
D ?= 02
RASM := python3 rasm/rasm.py
DAYS := $(sort $(basename $(wildcard day??.asm day??.rasm)))

all: $(DAYS)

%: %.asm
	nasm $(AFLAGS) $< -o $@.o
	gcc -g $@.o -o $@

# dayNN.rasm -> dayNN.gen.asm (generated, gitignored) -> dayNN
# rasm output carries its own debug info, so it is assembled without -g.
%.gen.asm: %.rasm
	$(RASM) build $< -o $@

%: %.gen.asm
	nasm -f elf64 $< -o $@.o
	gcc -g $@.o -o $@

run: day$(D)
	./day$(D) inputs/day$(D).txt

debug: day$(D)
	gdb -q --args ./day$(D) inputs/day$(D).txt

clean:
	rm -f day?? *.o *.gen.asm

.PRECIOUS: %.gen.asm
.PHONY: all run debug clean
