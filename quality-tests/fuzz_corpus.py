"""Create a new, synthetic, deterministic libFuzzer seed corpus."""
import argparse
import hashlib
import json
from pathlib import Path
from fuzz_parsers import CORPUS,MAX_INPUT,positive_controls

def main():
    p=argparse.ArgumentParser()
    p.add_argument("directory",type=Path)
    args=p.parse_args()
    directory=args.directory
    # Never overwrite or clear a pre-existing fuzz corpus.
    if directory.exists():
        p.error("Use a new corpus directory")
    positive_controls()
    directory.mkdir(parents=True,exist_ok=False)
    counts={}
    for index,(target,seeds) in enumerate(CORPUS.items()):
        count=0
        for payload in seeds:
            if len(payload)>MAX_INPUT:
                raise ValueError("Seed exceeds input bound")
            data=bytes([index])+payload
            path=directory/hashlib.sha256(data).hexdigest()
            if not path.exists():
                with path.open("xb") as handle:
                    handle.write(data)
                count+=1
        counts[target]=count
    print(json.dumps({"seedCounts":counts,"format":"target-byte-v1"},sort_keys=True))

if __name__=="__main__":
    main()
