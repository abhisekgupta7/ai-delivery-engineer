"""Run the API with an event loop the delivery worker supports.

Usage: python -m app [uvicorn options], e.g. python -m app --port 8000
"""

import asyncio
import sys

import uvicorn


def main() -> None:
    if sys.platform == "win32":
        # psycopg's async mode does not support the default ProactorEventLoop.
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    uvicorn.main(["app.main:app", *sys.argv[1:]])


if __name__ == "__main__":
    main()
