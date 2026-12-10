"""Render a wrongnumber run as an SVG "terminal screenshot" for the README.

    python docs/render_terminal.py OUT.svg -- <wrongnumber args...>
"""

import subprocess
import sys

from rich.console import Console
from rich.text import Text

out, args = sys.argv[1], sys.argv[sys.argv.index("--") + 1 :]
cwd = "examples/shop"
args = [a.replace("examples/shop/", "") for a in args]
shown = " ".join(args)
run = subprocess.run(
    [sys.executable, "-m", "wrongnumber.cli", *args, "--color", "always"],
    capture_output=True, text=True, cwd=cwd, env={**__import__("os").environ, "COLUMNS": "92"},
)
console = Console(record=True, width=94, force_terminal=True, color_system="truecolor", file=open("/dev/null", "w"))
console.print(Text.from_markup(f"[bold #7ee787]$[/] [bold]wrongnumber[/] {shown}"))
console.print(Text.from_ansi(run.stdout.rstrip()))
console.save_svg(out, title="wrongnumber")
print(f"wrote {out}")
