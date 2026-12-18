#!/bin/sh
# AI-2 CLI wrapper. The ai2 Python package is shipped at /usr/lib/ai2
# (version-independent of the system site-packages).
# -P: the folder the command is typed in is not searched for Python code. Without
# it a folder named ai2 there was loaded in place of AI-2's own (found on the
# reference laptop, 2026-12-18, with a test copy in the home).
PYTHONPATH=/usr/lib/ai2 exec /usr/bin/python3 -P -c "import sys; from ai2.cli import main; sys.exit(main())" "$@"
