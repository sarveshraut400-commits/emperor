import argparse
import sys
import webbrowser

from command_centre.config import CommandCentreConfig
from command_centre.mcp_server import CommandCentreMCPHandler
from command_centre.orchestrator import CommandCentreOrchestrator
from command_centre.security import TokenManager
from command_centre.server import CommandCentreWebApp, start_server


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Command Centre")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8787, help="Bind port (default 8787)")
    parser.add_argument("--max-workers", type=int, default=2, help="Max concurrent agents (default 2)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open browser automatically")
    parser.add_argument("--mcp-stdio", action="store_true", help="Run as local stdio MCP server")
    args = parser.parse_args()

    cfg = CommandCentreConfig(
        host=args.host,
        port=args.port,
        max_concurrent_agents=args.max_workers,
    )
    orchestrator = CommandCentreOrchestrator(config=cfg)

    if args.mcp_stdio:
        try:
            CommandCentreMCPHandler(orchestrator).serve_stdio()
        finally:
            orchestrator.shutdown()
        return

    tokens = TokenManager(cfg.token_path)
    app = CommandCentreWebApp(orchestrator=orchestrator, token_manager=tokens)
    httpd = start_server(app, host=cfg.host, port=cfg.port)

    url = f"http://{cfg.host}:{cfg.port}/"
    print("============================================================")
    print("  AI COMMAND CENTRE — EXECUTION HEADQUARTERS")
    print(f"  Dashboard URL : {url}")
    print(f"  MCP Endpoint  : {url}mcp  (Bearer or OAuth 2.1)")
    print(f"  Token File    : {cfg.token_path} ({tokens.masked_preview()})")
    print(f"  Concurrency   : max {cfg.max_concurrent_agents} agents")
    print("============================================================")
    sys.stdout.flush()

    if not args.no_browser:
        webbrowser.open(url)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down AI Command Centre...")
    finally:
        httpd.server_close()
        orchestrator.shutdown()


if __name__ == "__main__":
    main()
