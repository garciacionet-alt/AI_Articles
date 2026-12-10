"""``python -m agency_commons`` runs the same CLI as the ``agency-commons`` script.

The MCP server is launched this way when a client is configured with a
module rather than with the installed console script.
"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
