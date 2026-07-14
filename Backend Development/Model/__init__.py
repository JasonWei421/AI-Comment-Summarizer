"""Backend LLM analysis package.

This package contains the runtime implementation of our comment analysis pipeline.

- `Model.models` defines the Pydantic schemas used as stable interfaces between
  the backend and LLM agents.
- `Model.agents` contains the prompt-driven agent implementations and the deep
  pipeline orchestrator.
- `Model.config` contains environment-driven settings.

Longer design notes live in `Model/docs/`.
"""
