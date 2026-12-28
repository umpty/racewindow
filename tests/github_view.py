"""Renders the README as GitHub does and checks that every fence became one block."""

import re
import subprocess
import sys
from pathlib import Path

text = Path("README.md").read_text(encoding="utf-8")
shown = subprocess.run(
    ["gh", "api", "markdown", "-f", "mode=gfm", "-f", f"text={text}"],
    check=True,
    capture_output=True,
    text=True,
).stdout
blocks = len(re.findall(r"^ *```", text, re.MULTILINE)) // 2
if shown.count("<pre") != blocks or "```" in re.sub(r"<[^>]*>", "", shown):
    sys.exit(f"README: {blocks} fences, GitHub shows {shown.count('<pre')} blocks")
sys.stdout.write(f"README: {blocks} blocks, as GitHub shows them\n")
