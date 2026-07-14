"""Package entrypoint for Apify.

Apify's Dockerfile runs ``python -m my_actor`` which executes this module.
"""

import asyncio

from .main import main

if __name__ == '__main__':
    asyncio.run(main())