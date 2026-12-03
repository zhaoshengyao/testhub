"""Convert a mixed/non-UTF-8 text file to clean UTF-8 (lossy replace).

Usage: python read_mixed_encoding.py <src> <dst>
"""
import sys
from pathlib import Path


def main() -> None:
    src = Path(sys.argv[1])
    dst = Path(sys.argv[2])
    data = src.read_bytes()
    text = data.decode("utf-8", errors="replace")
    dst.write_text(text, encoding="utf-8")
    print(f"converted {len(data)} bytes -> {dst}")


if __name__ == "__main__":
    main()
