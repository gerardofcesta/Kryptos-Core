"""Start the gateway of `workspaces/local_llm_core` for the scripts that call this file. Otherwise use `kryptos-core serve`."""

from __future__ import annotations

import argparse
import pathlib
import sys

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from workspaces.local_llm_core.app import run_server
from workspaces.local_llm_core.config import HOST, PORT


def main() -> None:
    """Start the gateway at the address in the settings (127.0.0.1:8787 unless changed)."""
    argparse.ArgumentParser(description="Kryptos Core local gateway and interface.").parse_args()
    run_server(HOST, PORT)


if __name__ == "__main__":
    main()
