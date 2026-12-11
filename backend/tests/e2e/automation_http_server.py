"""Isolated browser verification server: scripted models, real local tools."""

from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.main import create_app
from tests.e2e.test_project_automation import setup


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8771)
    args = parser.parse_args()

    @asynccontextmanager
    async def lifespan(app):
        bench, run, _, _, _ = await setup(args.data_dir, two_tasks=True)
        app.state.workbench = bench
        print(f"AUTOMATION_RUN_ID={run.id}", flush=True)
        try:
            yield
        finally:
            await bench.close()

    app = create_app()
    app.router.lifespan_context = lifespan
    dist = Path(__file__).resolve().parents[3] / "frontend/dist"
    if (dist / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="preview-assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def frontend(path: str):
            if path.startswith("api/"):
                raise HTTPException(404)
            return FileResponse(dist / "index.html")

    uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
