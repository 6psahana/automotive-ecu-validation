"""Seed/key algorithm for SecurityAccess (0x27) level 1.

!!! DEMONSTRATION ONLY. NOT SECURE. !!!
Real ECUs use an OEM-secret algorithm (often delivered to testers as a "seed-key DLL"), keys
stored in an HSM, and on newer platforms certificate-based Authentication (UDS 0x29).
This XOR/rotate function only demonstrates the challenge-response *protocol*.
"""
SECRET = 0xA5C31F27


def compute_key(seed: bytes, level: int = 1) -> bytes:
    s = int.from_bytes(seed, "big") ^ SECRET
    rotated = ((s << 7) | (s >> 25)) & 0xFFFFFFFF
    return ((rotated + level) & 0xFFFFFFFF).to_bytes(4, "big")
