"""Command line: python -m baryon_addon validate FILE.bala | generate FILE.bala -l LANG [-o DIR] [-f]"""
import argparse
import sys

from . import ADDON_VERSION, generate, has_extension, validate

p = argparse.ArgumentParser(prog="baryon_addon", description=f"Baryon {ADDON_VERSION} addon (declared outputs)")
sub = p.add_subparsers(dest="cmd", required=True)
v = sub.add_parser("validate", help="validate a .bala (standard part with Baryon, [output] with the addon)")
v.add_argument("bala")
g = sub.add_parser("generate", help="generate Baryon front ends")
g.add_argument("bala")
g.add_argument("-l", "--lang", default="all")
g.add_argument("-o", "--out", default=".")
g.add_argument("-f", "--function", action="store_true")
a = p.parse_args()

text = open(a.bala).read()
ok, errors, warnings = validate(text)
for w in warnings:
    print(f"Warning: {w}")
for e in errors:
    print(f"Error: {e}")
if a.cmd == "validate":
    print(f"{a.bala}: {'valid' if ok else 'NOT valid'}{' (uses the [output] extension)' if has_extension(text) else ''}")
    sys.exit(0 if ok else 1)
if not ok:
    sys.exit(1)
r = generate(a.bala, a.lang, a.out, a.function)
print(r.stdout + r.stderr)
sys.exit(r.returncode)
