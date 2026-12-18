"""Install a new, owner-only Google Map Tiles API key in an interactive terminal."""
import getpass
import os
import re
import sys
import warnings
from pathlib import Path

if not sys.stdin.isatty():
    sys.exit("Run from a private interactive terminal.")
warnings.simplefilter("error", getpass.GetPassWarning)
os.umask(0o077)
target = Path.home() / ".config/meshdeck/google-tiles.key"
if target.exists():
    sys.exit("An existing key is installed. No changes made.")
value = getpass.getpass("Google Map Tiles API key (hidden): ").strip()
if not re.fullmatch(r"[A-Za-z0-9_-]{30,128}", value):
    sys.exit("Unexpected key format. Nothing saved.")
with target.open("x", encoding="ascii") as output:
    output.write(value)
print("Saved privately on 705. No requests sent.")
