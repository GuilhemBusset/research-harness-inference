"""`python -m rhi_cli` is the `rhi` command: the proxy command of `rhi host ssh-config` runs the CLI
this way, with the interpreter that runs it, whatever the student's `PATH` holds."""

import sys

from rhi_cli.main import main

if __name__ == "__main__":
    sys.exit(main())
