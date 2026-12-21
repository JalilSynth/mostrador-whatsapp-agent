"""`mostrador demo` runs the agent and the simulator together. `mostrador serve` runs only the agent."""

from __future__ import annotations

import argparse
import asyncio
import logging

import uvicorn

from .config import Settings
from .server import create_app
from .simulator import Simulator


def main() -> None:
    ap = argparse.ArgumentParser(prog="mostrador", description=__doc__)
    ap.add_argument("command", choices=["demo", "serve"])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--sim-port", type=int, default=9000)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = Settings()
    if a.command == "serve":
        uvicorn.run(create_app(cfg), host=a.host, port=a.port, log_level="warning")
        return
    cfg.graph_url = f"http://127.0.0.1:{a.sim_port}/v26.0"
    sim = Simulator(cfg, f"http://127.0.0.1:{a.port}/webhook")

    async def both():
        servers = [uvicorn.Server(uvicorn.Config(app, host=a.host, port=port, log_level="warning"))
                   for app, port in ((create_app(cfg), a.port), (sim.app(), a.sim_port))]
        print(f"Phone:   http://127.0.0.1:{a.sim_port}\nConsole: http://127.0.0.1:{a.port}/console"
              f"  (admin token: {cfg.admin_token})\nBrain:   {cfg.brain}")
        await asyncio.gather(*(s.serve() for s in servers))

    asyncio.run(both())


if __name__ == "__main__":
    main()
