"""Compare demo rows before cleanup without storing their contents."""

import hashlib
import json
from collections.abc import Sequence
from typing import cast

from sqlalchemy import ColumnElement, Table, Text, func, select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import Session

from onyx.db.models import Base


def snapshot_rows(
    db: Session,
    tables: Sequence[tuple[type[Base], ColumnElement[bool]]],
    *,
    ignore_columns: Sequence[str] = (),
) -> str:
    rows = []
    for model, predicate in tables:
        table = cast(Table, model.__table__)
        configuration = func.to_jsonb(table.table_valued())
        if ignore_columns:
            configuration = configuration.op("-")(array(ignore_columns))
        statement = select(configuration.cast(Text)).where(predicate).with_for_update()
        rows.append(sorted(db.scalars(statement)))
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()
