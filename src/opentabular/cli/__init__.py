"""The `otab` command. Each module adds its commands to the group in `base`."""
from opentabular.cli import data, model, query, serve, users  # noqa: F401  (registers the commands)
from opentabular.cli.base import main  # noqa: F401
