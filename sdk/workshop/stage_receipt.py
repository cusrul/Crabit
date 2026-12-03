"""Write the build receipt in a private WSL staging directory before publication."""

import os
from pathlib import Path
import sys


def main():
    version = Path(sys.argv[1])
    contents = sys.stdin.buffer.read(32_769)
    if not contents or len(contents) > 32_768:
        raise ValueError("Invalid build receipt length")
    pending = version / "build-receipt.tmp"
    with pending.open("xb") as output:
        output.write(contents)
        output.flush()
        os.fsync(output.fileno())
    pending.rename(version / "build-receipt.json")


if __name__ == "__main__":
    main()
