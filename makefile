# Usage:  make day01         build day01 from day01.asm
#         make run D=01      build, then run on inputs/day01_sample.txt
#         make debug D=01    build, then open in gdb with the input as argument
AFLAGS := -f elf64 -g -F dwarf
D ?= 02
DAYS := $(basename $(wildcard day??.asm))

all: $(DAYS)

%: %.asm
	nasm $(AFLAGS) $< -o $@.o
	gcc -g $@.o -o $@

run: day$(D)
	./day$(D) inputs/day$(D).txt

debug: day$(D)
	gdb -q --args ./day$(D) inputs/day$(D).txt

clean:
	rm -f day?? *.o

.PHONY: all run debug clean
