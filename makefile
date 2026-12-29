# Usage:  make day01         build day01 from day01.asm (or from day01.rasm via rasm/)
#         make run D=01      build, then run on inputs/day01_sample.txt
#         make debug D=01    build, then open in gdb with the input as argument
#
# Shared code goes in lib/ (.asm or .rasm); every day is linked against all of it.
AFLAGS := -f elf64 -g -F dwarf
D ?= 02
RASM := python3 rasm/rasm.py
DAYS := $(sort $(basename $(wildcard day??.asm day??.rasm)))
LIB := $(patsubst %.rasm,%.o,$(patsubst %.asm,%.o,$(filter-out %.gen.asm,$(wildcard lib/*.asm lib/*.rasm))))

all: $(DAYS)

# dayNN.rasm -> dayNN.gen.asm (generated, gitignored) -> dayNN
%.gen.asm: %.rasm
	$(RASM) build $< -o $@

# lib/foo.rasm -> lib/foo.gen.asm -> lib/foo.o, lib/foo.asm -> lib/foo.o
lib/%.o: lib/%.gen.asm
	nasm $(AFLAGS) $< -o $@

lib/%.o: lib/%.asm
	nasm $(AFLAGS) $< -o $@

%: %.asm $(LIB)
	nasm $(AFLAGS) $< -o $@.o
	gcc -g $@.o $(LIB) -o $@

%: %.gen.asm $(LIB)
	nasm $(AFLAGS) $< -o $@.o
	gcc -g $@.o $(LIB) -o $@

run: day$(D)
	./day$(D) inputs/day$(D).txt

debug: day$(D)
	gdb -q --args ./day$(D) inputs/day$(D).txt

clean:
	rm -f day?? *.o *.gen.asm lib/*.o lib/*.gen.asm

.PRECIOUS: %.gen.asm lib/%.o
.PHONY: all run debug clean
