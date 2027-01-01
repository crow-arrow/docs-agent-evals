"""The command docs-agent-hub: starts the panel."""

import argparse
import os
from pathlib import Path

import uvicorn

from docs_agent_hub.app import create_app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="docs-agent-hub", description=__doc__)
    parser.add_argument(
        "--host", default="127.0.0.1", help="default: 127.0.0.1, only this computer"
    )
    port = os.environ.get("PORT", "8100")
    parser.add_argument("--port", type=int, default=port, help="default: PORT, or 8100")
    parser.add_argument(
        "--data", type=Path, default=Path("."), help="the folder for the list of agents"
    )
    args = parser.parse_args(argv)
    uvicorn.run(create_app(args.data), host=args.host, port=args.port)
    return 0
