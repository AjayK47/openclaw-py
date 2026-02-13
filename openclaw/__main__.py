"""
This file lets you run the package directly:
    python -m openclaw

When Python sees `python -m <package>`, it looks for __main__.py in that package
and runs it. This is a convenient entry point that delegates to our CLI.

Without this file, `python -m openclaw` would give:
    "No module named openclaw.__main__"
"""

from openclaw.cli.app import app

if __name__ == "__main__":
    app()
