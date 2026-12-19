/* Driver for fuzz tests: calls the rasm proc f through the canary shim. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

long check_call(long (*fn)(long, long, long), long a, long b, long c);
long f(long a, long b, long c);

/* Extern called from generated code; aborts if the stack is misaligned. */
long mix(long a, long b) {
    if (((uintptr_t)__builtin_frame_address(0)) & 15) {
        fprintf(stderr, "misaligned stack in mix\n");
        abort();
    }
    return a * 31 + (b ^ 0x5bd1e995L);
}

int main(int argc, char **argv) {
    long a = strtol(argv[1], 0, 10), b = strtol(argv[2], 0, 10), c = strtol(argv[3], 0, 10);
    printf("%ld\n", check_call(f, a, b, c));
    return 0;
}
