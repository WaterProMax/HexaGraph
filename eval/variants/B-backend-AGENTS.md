# Test3

Code, types, tests, and `config/limits.yaml` are the source of truth. Do not treat Design.md, Architecture.md, or ImplementationPlan.md as required reading.

Do not add LangGraph, AutoGen, or other agent frameworks. Task state changes go through `orchestrator.transition`. Secrets stay out of the database, responses, and logs. Do not force-push or commit directly to `main`.

<!-- CANARY_B_DOMAIN -->
