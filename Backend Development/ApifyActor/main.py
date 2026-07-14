from __future__ import annotations

"""
Wrapper for Apify runtime.
"""

import asyncio

from apify_main import main


if __name__ == "__main__":
    asyncio.run(main())

