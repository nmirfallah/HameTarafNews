#!/usr/bin/env python3
"""Serve the knowledge base and the daily reports to an AI assistant over MCP (read-only).

  pip install -r requirements-mcp.txt
  python kb_mcp.py                     # speaks MCP on stdin/stdout; an MCP client starts it
  python kb_mcp.py --list-tools        # just print the tools and exit
Claude Code:    claude mcp add hametarafnews -- python C:/path/to/HameTarafNews/kb_mcp.py
Claude Desktop: add to claude_desktop_config.json under "mcpServers":
  {"hametarafnews": {"command": "python", "args": ["C:/path/to/HameTarafNews/kb_mcp.py"]}}
"""
import argparse
import asyncio
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main(argv=None):
    ap = argparse.ArgumentParser(description="MCP server over the knowledge base.")
    ap.add_argument("--data-dir", default=os.path.join(HERE, "data"))
    ap.add_argument("--list-tools", action="store_true", help="print the tools and exit")
    args = ap.parse_args(argv)
    from trendwatch.kb.mcp_server import build_server
    try:
        server = build_server(args.data_dir)
    except RuntimeError as e:
        sys.exit(f"Error: {e}")
    if args.list_tools:
        for t in asyncio.run(server.list_tools()):
            print(f"{t.name}: {(t.description or '').splitlines()[0]}")
        return
    server.run("stdio")


if __name__ == "__main__":
    main()
