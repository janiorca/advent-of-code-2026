"""Value types used in signatures and variable declarations."""

# type -> (width in bits, signed)
TYPES = {
    "i8": (8, True), "u8": (8, False),
    "i16": (16, True), "u16": (16, False),
    "i32": (32, True), "u32": (32, False),
    "i64": (64, True), "u64": (64, False),
    "ptr": (64, False),
}
RET_ONLY = {"void", "noreturn"}
RESERVED_FLOAT = {"f32", "f64"}
DEFAULT_TYPE = "i64"


def width(t: str) -> int:
    return TYPES[t][0]


def signed(t: str) -> bool:
    return TYPES[t][1]
