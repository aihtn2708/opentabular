"""The semantic model: tables, columns, measures, relationships, roles.

`objects` holds the in-memory model, `tmdl` reads TMDL folders into it, and
`edit` changes TMDL files in place.
"""
from opentabular.model.objects import (  # noqa: F401
    CalcItem,
    Column,
    Measure,
    Model,
    ModelError,
    Relationship,
    Role,
    Table,
)
