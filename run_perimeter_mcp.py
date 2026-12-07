import json
import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    directory = Path(__file__).resolve().parent
    config_path = directory / "information_for_mcp.txt"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    server = config["mcpServers"]["perimeter"]

    environment = os.environ.copy()
    environment.update(server.get("env", {}))

    command = [server["command"], *server.get("args", [])]
    process = subprocess.run(command, cwd=directory, env=environment, check=False)
    return process.returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Cannot start perimeter MCP server: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
