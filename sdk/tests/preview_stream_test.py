"""Smoke test for the built-in Timer's local NanoUI preview pipe."""

import subprocess
import sys


def main(executable):
    command = [executable, "--stream"]
    result = subprocess.run(
        command, input=b"OK\nBACK\n", capture_output=True, check=True, timeout=5
    )
    size = 128 * 64 // 8
    frame_bytes = result.stdout
    if len(frame_bytes) != size * 3:
        raise ValueError("Expected exactly three packed frames")
    frames = [frame_bytes[i:i + size] for i in range(0, len(frame_bytes), size)]
    if not all(any(frame) for frame in frames) or len(set(frames)) != 3:
        raise ValueError("Timer entry, OK and BACK should produce distinct non-empty frames")
    for invalid in (b"UNKNOWN\n", b"TICK", b"TICK\0\n", b"A" * 20 + b"\n"):
        refused = subprocess.run(command, input=invalid, capture_output=True, timeout=5)
        if refused.returncode != 1 or len(refused.stdout) != size:
            raise ValueError(f"Protocol accepted malformed input: {invalid!r}")
    print("Timer stream: startup, OK, BACK and command rejection passed")


if __name__ == "__main__":
    main(sys.argv[1])
