"""gridclear-bugfix-05 争用失败测：抢重算卡位双成必须不发生。

键「重算过滤卡位」：同一时段的重算写口由 recalc_locks 互斥。
SQLite 的库级写锁会把并发写事务串行化，因此真实争用场景用
「另一连接已持未提交卡位」复现：N 个重算请求必须全部 409，
持锁连接自身提交后正式累计只新增一行；且成功路径仍带作废过滤。
"""
from __future__ import annotations

import threading

import db
from conftest import auth

RECALC_PATH = "/api/imbalance/recalc"


def _hold_recalc_lock(pid: int, holder: str = "race-holder"):
    """独立连接持有已提交的活卡位，模拟在途重算（卡位获取是独立短事务）。"""
    conn = db.connect()
    conn.execute(
        """INSERT INTO recalc_locks(lock_key,period_id,holder,acquired_at,ttl_seconds)
           VALUES (?,?,?,?,?)""",
        (db.recalc_lock_key(pid), pid, holder, db.now_iso(), 60),
    )
    conn.commit()
    return conn


def _race(client, headers, pid: int, workers: int = 8) -> list[tuple[int, dict]]:
    barrier = threading.Barrier(workers)
    results: list[tuple[int, dict]] = []
    errors: list[Exception] = []

    def hit():
        try:
            barrier.wait()
            resp = client.post(
                RECALC_PATH, headers=headers, json={"period_id": pid}
            )
            results.append((resp.status_code, resp.json() if resp.text else {}))
        except Exception as exc:  # pragma: no cover - 并发异常视为失败证据
            errors.append(exc)

    threads = [threading.Thread(target=hit) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    return results


def test_race_gc_b05_recalc(recalc_skip_void_filter_gap):
    """争用失败测：卡位被持有时，并发重算无一成功（过滤跳过双成不发生）。"""
    ctx = recalc_skip_void_filter_gap
    client, headers, pid = ctx.client, ctx.headers, ctx.period_id

    holder_conn = _hold_recalc_lock(pid)
    try:
        results = _race(client, headers, pid, workers=8)
        statuses = sorted(status for status, _ in results)
        assert statuses == [409] * 8, f"出现双成/非争用错误: {results}"
        for _, body in results:
            assert "卡位" in body["detail"]

        # 争用期间正式累计零新行
        assessments = [
            a
            for a in client.get("/api/imbalance/list", headers=headers).json()["items"]
            if a["period_id"] == pid and a["assessment_kind"] == "formal"
        ]
        assert assessments == []

        # 争用失败留痕到操作审计
        logs = client.get(
            "/api/audit/logs", headers=headers, params={"action": "争用失败"}
        ).json()["items"]
        assert any(
            log["target"] == db.recalc_lock_key(pid) for log in logs
        ), "争用失败必须留痕"
    finally:
        holder_conn.execute(
            "DELETE FROM recalc_locks WHERE lock_key=?",
            (db.recalc_lock_key(pid),),
        )
        holder_conn.commit()
        holder_conn.close()
    # 持锁事务回滚后，卡位释放，单个重算可成功且仍带作废过滤
    ok = client.post(RECALC_PATH, headers=headers, json={"period_id": pid})
    assert ok.status_code == 200
    winner = ok.json()
    assert winner["base_mwh"] == ctx.valid_base_mwh
    assert winner["voided_excluded_ids"] == [ctx.voided_entry_id]
    assert ctx.voided_entry_id not in winner["source_entry_ids"]

    rows = [
        a
        for a in client.get("/api/imbalance/list", headers=headers).json()["items"]
        if a["period_id"] == pid and a["assessment_kind"] == "formal"
    ]
    assert len(rows) == 1
    assert rows[0]["assessed_mwh"] == ctx.valid_base_mwh


def test_recalc_lock_released_after_commit(recalc_skip_void_filter_gap):
    """卡位随重算事务结束释放，后续串行重算可再次获得，不留死锁。"""
    ctx = recalc_skip_void_filter_gap
    client, headers, pid = ctx.client, ctx.headers, ctx.period_id
    first = client.post(RECALC_PATH, headers=headers, json={"period_id": pid})
    assert first.status_code == 200
    second = client.post(RECALC_PATH, headers=headers, json={"period_id": pid})
    assert second.status_code == 200
    assert second.json()["base_mwh"] == ctx.valid_base_mwh

    with db.connect() as conn:
        left = conn.execute(
            "SELECT COUNT(*) c FROM recalc_locks WHERE lock_key=?",
            (db.recalc_lock_key(pid),),
        ).fetchone()["c"]
    assert left == 0, "重算卡位提交后须释放，不得残留在阻塞锁页"


def test_race_lock_audit_trail(recalc_skip_void_filter_gap):
    """重算卡位复用锁通道，获取/争用/释放全链路有审计痕迹。"""
    ctx = recalc_skip_void_filter_gap
    client, headers, pid = ctx.client, ctx.headers, ctx.period_id
    assert (
        client.post(RECALC_PATH, headers=headers, json={"period_id": pid}).status_code
        == 200
    )
    logs = client.get("/api/audit/logs", headers=headers).json()["items"]
    actions = {log["action"] for log in logs}
    assert "获取锁" in actions
    assert "考核重算" in actions
