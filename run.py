#!/usr/bin/env python3
"""Start the ESXi Manager web console.

    python run.py                 # http://0.0.0.0:8000
    python run.py --port 9000     # different port
    python run.py --reload        # auto-restart while developing
"""
from __future__ import annotations

import argparse

import uvicorn

from app.config import settings


def main() -> None:
    parser = argparse.ArgumentParser(description="ESXi Manager web console")
    parser.add_argument("--host", default=settings.host, help="bind address")
    parser.add_argument("--port", type=int, default=settings.port, help="bind port")
    parser.add_argument("--reload", action="store_true", help="reload on code changes")
    parser.add_argument(
        "--log-level", default="info", choices=["critical", "error", "warning", "info", "debug"]
    )
    args = parser.parse_args()

    print("ESXi Manager -> http://%s:%d" % (
        "localhost" if args.host in ("0.0.0.0", "") else args.host, args.port
    ))
    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level=args.log_level,
    )


if __name__ == "__main__":
    main()
