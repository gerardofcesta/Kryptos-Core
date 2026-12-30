"""Entry point of the packaged desktop program."""

from __future__ import annotations

import multiprocessing

if __name__ == "__main__":
    # The packaged program starts itself again to read PDF and Word files: that copy must stop here.
    multiprocessing.freeze_support()

    from workspaces.local_llm_core.desktop import main

    raise SystemExit(main())
