"""gridclear-bugfix-05 路径甲（同事务作废过滤）失败测与通过测。

失败测甲：重算若跳过作废过滤，正式累计仍会含作废结算键——
重算响应的基数应只认未作废正式结算，落库的重算考核行须与
过滤后基数一致；过滤条件必须进入重算写口的同一提交，
禁止只改累计显示。
"""
from __future__ import annotations

from conftest import auth, formal_ledger, sum_energy

RECALC_PATH = "/api/imbalance/recalc"
PENALTY_RATE_YUAN_PER_MWH = 240.0


def _recalc(client, headers, pid: int, *, expect: int = 200):
    resp = client.post(RECALC_PATH, headers=headers, json={"period_id": pid})
    assert resp.status_code == expect, resp.text
    return resp


def _formal_assessments(client, headers, pid: int) -> list[dict]:
    return [
        a
        for a in client.get("/api/imbalance/list", headers=headers).json()["items"]
        if a["period_id"] == pid and a["assessment_kind"] == "formal"
    ]


def test_recalc_base_excludes_voided_settlement_keys(recalc_skip_void_filter_gap):
    """通过测（修复后）：重算基数剔除作废结算键。"""
    ctx = recalc_skip_void_filter_gap
    client, headers, pid = ctx.client, ctx.headers, ctx.period_id

    before_rows = _formal_assessments(client, headers, pid)
    resp = _recalc(client, headers, pid).json()

    # 基数口径：仅未作废 formal，且作废键 id 不得出现在有效键清单里
    assert resp["base_mwh"] == ctx.valid_base_mwh
    assert resp["base_mwh"] < ctx.gross_base_mwh
    assert ctx.voided_entry_id not in resp["source_entry_ids"]
    assert sorted(resp["source_entry_ids"]) == sorted(r["id"] for r in ctx.valid_rows)
    assert resp["voided_excluded_ids"] == [ctx.voided_entry_id]
    # 考核金额随过滤后基数计算，而不是虚高基数
    assert resp["penalty_yuan"] == round(ctx.valid_base_mwh * PENALTY_RATE_YUAN_PER_MWH, 2)

    # 正式累计新增且仅新增一条 formal 重算考核行
    after_rows = _formal_assessments(client, headers, pid)
    assert len(after_rows) == len(before_rows) + 1
    newest = max(after_rows, key=lambda r: r["id"])
    assert newest["assessed_mwh"] == ctx.valid_base_mwh
    assert newest["penalty_yuan"] == resp["penalty_yuan"]


def test_recalc_rolls_back_when_void_filter_absent(recalc_skip_void_filter_gap):
    """失败测甲：过滤失败则事务失败，正式累计无新行。

    用一个被全部作废的时段复现「过滤无有效基数」：
    甲写法必须整笔回滚，不得留下 formal 考核新行。
    """
    ctx = recalc_skip_void_filter_gap
    client, headers, pid = ctx.client, ctx.headers, ctx.period_id
    for row in formal_ledger(client, headers, pid):
        if int(row.get("voided", 0)) == 0:
            r = client.post(
                f"/api/settlements/{row['id']}/void",
                headers=headers,
                json={"reason": "b05全部作废"},
            )
            assert r.status_code == 200

    before = _formal_assessments(client, headers, pid)
    resp = _recalc(client, headers, pid, expect=409)
    assert "作废" in resp.json()["detail"]
    after = _formal_assessments(client, headers, pid)
    # 事务回滚：正式累计零新行
    assert [r["id"] for r in after] == [r["id"] for r in before]


def test_recalc_requires_congestion_lock(client):
    """重算沿用正式考核的阻塞锁前置，缺锁整笔拒写。"""
    from conftest import first_period_id, settle_formal_period

    headers = auth(client)
    pid = first_period_id(client, headers)
    settle_formal_period(client, headers, pid)
    resp = client.post(RECALC_PATH, headers=headers, json={"period_id": pid})
    assert resp.status_code == 409
    assert _formal_assessments(client, headers, pid) == []


def test_recalc_writes_audit_with_filter_evidence(recalc_skip_void_filter_gap):
    """审计留痕须能区分过滤缺失与累计虚高：审计证据随重算提交。"""
    ctx = recalc_skip_void_filter_gap
    client, headers, pid = ctx.client, ctx.headers, ctx.period_id
    _recalc(client, headers, pid)

    logs = client.get(
        "/api/audit/logs", headers=headers, params={"action": "考核重算"}
    ).json()["items"]
    targets = [log for log in logs if log["target"] == f"period:{pid}"]
    assert targets, "重算必须写审计动作「考核重算」"
    import json

    detail = json.loads(targets[0]["detail_json"])
    # 分表看：过滤口径与累计结果分别留痕，禁只改考核数
    assert detail["voided_excluded_ids"] == [ctx.voided_entry_id]
    assert detail["base_mwh"] == ctx.valid_base_mwh
    assert detail["gross_mwh"] == ctx.gross_base_mwh
    assert detail["assessment_id"] > 0


def test_viewer_cannot_recalc(recalc_skip_void_filter_gap):
    """只读账号不可触发重算写口。"""
    ctx = recalc_skip_void_filter_gap
    vh = auth(ctx.client, "viewer", "view123")
    resp = ctx.client.post(
        RECALC_PATH, headers=vh, json={"period_id": ctx.period_id}
    )
    assert resp.status_code == 403


def test_void_ledger_key_is_marked_not_deleted(recalc_skip_void_filter_gap):
    """作废是标记而非物理删除：流水仍可查，且不再进有效累计。"""
    ctx = recalc_skip_void_filter_gap
    client, headers = ctx.client, ctx.headers
    ledger = formal_ledger(client, headers, ctx.period_id)
    victim = next(r for r in ledger if r["id"] == ctx.voided_entry_id)
    assert int(victim["voided"]) == 1
    assert victim["void_reason"] == "b05作废结算键"
    assert sum_energy(r for r in ledger if int(r.get("voided", 0)) == 0) == ctx.valid_base_mwh
