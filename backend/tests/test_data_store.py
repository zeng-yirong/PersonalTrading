# ------------------------------------------------------------------ DuckDB 连接模式
def test_connect_follows_process_write_mode(monkeypatch, tmp_path):
    """进程内已有写连接时，后续只读连接必须跟随写模式（否则 DuckDB 报配置冲突）。"""
    from app.data import store

    fake = tmp_path / "market.duckdb"
    fake.write_bytes(b"")
    calls: list[bool] = []

    class FakeConn:
        def close(self):
            return None

    def fake_connect(path, read_only=False):
        calls.append(read_only)
        return FakeConn()

    monkeypatch.setattr(store, "db_path", lambda: fake)
    monkeypatch.setattr(store.duckdb, "connect", fake_connect)
    monkeypatch.setattr(store, "_process_write", False)

    store.connect()                      # 第一次写：进程进入写模式
    store.connect(read_only=True)        # 之后只读必须跟随

    assert calls == [False, False]
    assert store._process_write is True

