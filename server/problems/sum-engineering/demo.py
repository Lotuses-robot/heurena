#!/usr/bin/env python3
"""Reference solution: read `n` from standard input, print n*(n+1)/2.

This is the shape every AHC submission has -- read from stdin, write to
stdout, exit. Nothing here knows about Heurena.

    echo 42 | python3 demo.py
"""

import sys


def main() -> None:
    n = int(sys.stdin.readline())
    print(n * (n + 1) // 2)


if __name__ == "__main__":
    main()
