"""The activity page's app: the FastAPI CLI's entrypoint (`[tool.fastapi]` in pyproject.toml)."""

from velib.web.main import create_app

app = create_app()
