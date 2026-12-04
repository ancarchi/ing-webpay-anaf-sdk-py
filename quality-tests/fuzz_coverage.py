"""Opt-in coverage-guided fuzz target, with synthetic inputs and no provider I/O.

Generate seeds separately with fuzz_corpus.py. Pass libFuzzer options to this
script; target selector is the first byte. Requires a supported Atheris wheel.
"""
from __future__ import annotations
import sys
import atheris

with atheris.instrument_imports():
    from fuzz_parsers import CORPUS,MAX_INPUT,check,positive_controls

TARGETS=tuple(CORPUS)

@atheris.instrument_func
def test_one_input(data: bytes):
    if not data or len(data)>MAX_INPUT+1:
        return
    target=TARGETS[data[0]%len(TARGETS)]
    check(target,data[1:])

def main():
    if not __debug__:
        raise RuntimeError("Assertions must remain enabled")
    positive_controls()
    atheris.Setup(sys.argv,test_one_input)
    atheris.Fuzz()

if __name__=="__main__":
    main()
