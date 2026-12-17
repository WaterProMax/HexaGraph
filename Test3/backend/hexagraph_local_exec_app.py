"""Local workstation backend entry (developer launcher only).

Injects ``ExecutionPolicy(local_execution_authorized=True)`` so legacy local
execution (worktree, tools, execution trace) can run against the configured
``TEST3_DATA_DIR`` / ``Test3/data/``.  Keeps ``simulated=False`` (default).

Use this instead of ``app.main:app`` when you need local execution authorized
without enabling the simulated executor.  Full ``create_app`` lifespan still
loads ``.env``, runs migrations, restores runs from snapshot, and starts the
5s schedule loop.

From ``Test3/backend`` (no ``--reload``):

    uv run uvicorn hexagraph_local_exec_app:app --host 127.0.0.1 --port 8765
"""

from app.execution.simulation import ExecutionPolicy
from app.main import create_app

app = create_app(execution_policy=ExecutionPolicy(local_execution_authorized=True))