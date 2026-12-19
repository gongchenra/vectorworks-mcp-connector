#!/usr/bin/env python3
"""Check a folder before publishing: refuse if any file contains a blocked word.

Usage:  python3 check_publish.py <folder> <blocklist.txt>

The blocklist is a plain text file, one regular expression per line (case-insensitive,
lines starting with # are comments). Keep your blocklist OUTSIDE the published folder -
it lists the very words you don't want to publish (office name, project numbers, clients).
Exit code 0 = clean, 1 = something found (each hit is listed with file and line).
"""
import os, re, sys

SKIP_DIRS = {".git", "__pycache__"}
TEXT_EXT = {".py", ".md", ".json", ".sh", ".txt", ".toml", ".yml", ".yaml", ".cfg", ".gitignore", ""}

def load(path):
    pats = []
    for line in open(path, encoding="utf-8"):
        line = line.rstrip("\n")
        if line.strip() and not line.lstrip().startswith("#"):
            pats.append(re.compile(line, re.IGNORECASE))
    return pats

def main(folder, blocklist):
    pats, hits, checked, binary = load(blocklist), [], 0, []
    bl = os.path.realpath(blocklist)
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            p = os.path.join(root, f)
            rel = os.path.relpath(p, folder)
            if os.path.realpath(p) == bl:
                hits.append((rel, 0, "the blocklist itself is inside the publish folder")); continue
            ext = os.path.splitext(f)[1].lower() if not f.startswith(".") else ""
            if ext not in TEXT_EXT:
                binary.append(rel)
            for pat in [re.compile(r"x^")] + pats:   # also check file names
                if pat.search(rel):
                    hits.append((rel, 0, "file name matches " + pat.pattern))
            try:
                text = open(p, encoding="utf-8").read()
            except UnicodeDecodeError:
                continue
            checked += 1
            for n, line in enumerate(text.splitlines(), 1):
                for pat in pats:
                    if pat.search(line):
                        hits.append((rel, n, line.strip()[:100]))
    print("Checked %d text files against %d patterns." % (checked, len(pats)))
    if binary:
        print("Not text, check these by eye: " + ", ".join(sorted(binary)))
    if hits:
        print("\nFOUND %d problem(s) - do not publish:" % len(hits))
        for rel, n, what in hits:
            print("  %s:%s  %s" % (rel, n, what))
        return 1
    print("Clean - nothing from the blocklist found.")
    return 0

if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__); sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2]))
