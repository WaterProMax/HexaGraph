"""Dedicated browser server for the rework closed-loop spec.

Test-only.  It never registers routes into production ``create_app``; the small
``/api/e2e/rework`` state route lives only on the local app object created here.
"""

from __future__ import annotations

import argparse
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.main import create_app
from tests.e2e.test_rework_closed_loop import setup


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--port", type=int, default=8782)
    args = parser.parse_args()
    root = args.data_dir or Path(tempfile.mkdtemp(prefix="hexagraph-rework-e2e-"))

    @asynccontextmanager
    async def lifespan(app):
        app_obj, bench, run = await setup(root)
        app.state.workbench = bench
        print(f"REWORK_RUN_ID={run.id}", flush=True)
        try:
            yield
        finally:
            await bench.close()

    app = create_app()
    app.router.lifespan_context = lifespan
    @app.get("/api/e2e/rework", include_in_schema=False)
    async def e2e_state():
        bench = app.state.workbench
        run = next(iter(bench.runs.values()))
        return {"run_id": run.id, "project_id": run.project_id}

    dist = Path(__file__).resolve().parents[3] / "frontend/dist"
    if (dist / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="rework-assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def frontend(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            return FileResponse(dist / "index.html")

    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()