from groundsql.schema import relevant_tables, tokens


def test_tokens_split_identifiers_and_stem():
    assert {"order", "item"} <= tokens("order_items")
    assert "category" in tokens("categories")
    assert "the" not in tokens("the customers")


def test_render_includes_keys_and_samples(db):
    text = db.tables["orders"].render()
    assert "order_id INTEGER PRIMARY KEY" in text
    assert "FOREIGN KEY customer_id -> customers.customer_id" in text
    assert "-- e.g." in text  # sample values for TEXT columns


def test_retrieval_picks_matching_tables_and_join_partners(db):
    names = {t.name for t in relevant_tables("Which return reason is most common?", db.tables, top_k=1)}
    assert "returns" in names
    # returns references orders and products, so the join path is shown too
    assert {"orders", "products"} <= names


def test_retrieval_uses_sample_values(db):
    # 'Footwear' only appears as a value in categories.category_name
    names = {t.name for t in relevant_tables("revenue from Footwear", db.tables, top_k=2)}
    assert "categories" in names


def test_retrieval_falls_back_to_full_schema_when_nothing_matches(db):
    assert len(relevant_tables("zzz qqq", db.tables, top_k=2)) == len(db.tables)


def test_categorical_columns_list_every_value(db):
    status = next(c for c in db.tables["orders"].columns if c.name == "status")
    assert status.complete
    assert set(status.samples) == {"delivered", "shipped", "cancelled", "processing"}
    assert "status TEXT  -- one of" in db.tables["orders"].render()
    name = next(c for c in db.tables["customers"].columns if c.name == "full_name")
    assert not name.complete and len(name.samples) == 3
