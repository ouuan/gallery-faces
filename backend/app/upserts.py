from sqlalchemy.dialects.postgresql import insert


def replace_on_conflict(table, values, *, key, replace):
    statement = insert(table).values(values)
    return statement.on_conflict_do_update(index_elements=key, set_={name: statement.excluded[name] for name in replace})
