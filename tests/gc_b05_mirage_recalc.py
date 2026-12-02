"""gridclear-bugfix-05 路径乙（影子重算队列）失败测与败方记痕校验。

失败测乙盯偏差考核页把作废键映成有效基数：
即便走影子队列，服务端原子刷新时的基数口径也必须剔除作废键；
本仓择路径甲落地，乙写口不得存在（败方记痕）。
"""
from __future__ import annotations

from conftest import auth

RECALC_PATH = "/api/imbalance/recalc"
MIRAGE_RECALC_PATH = "/api/imbalance/mirage_recalc"
MIRAGE_QUEUE_PATH = "/api/imbalance/mirage_queue"


def test_page_base_maps_voided_key_as_invalid(recalc_skip_void_filter_gap):
    """失败测乙：偏差考核页的有效基数不得把作废键映成有效。

    页面口径由服务端接口供给（重算响应 + 看板），
    作废键只能出现在排除清单，不能进 source/有效基数。
    """
    ctx = recalc_skip_void_filter_gap
    client, headers, pid = ctx.client, ctx.headers, ctx.period_id
    body = client.post(RECALC_PATH, headers=headers, json={"period_id": pid}).json()

    # 页面「有效基数」映射
    assert body["base_mwh"] == ctx.valid_base_mwh
    assert body["voided_excluded_ids"] == [ctx.voided_entry_id]
    assert ctx.voided_entry_id not in body["source_entry_ids"]

    # 出清看板页的有效结算基数（过滤缺失与累计虚高分表看）
    board = client.get(f"/api/market/dashboard/{pid}", headers=headers).json()
    assert board["effective_settlement_mwh"] == ctx.valid_base_mwh
    assert board["gross_formal_mwh"] == ctx.gross_base_mwh
    assert board["voided_mwh"] == round(
        ctx.gross_base_mwh - ctx.valid_base_mwh, 4
    )


def test_mirage_recalc_endpoint_does_not_exist(recalc_skip_void_filter_gap):
    """败方记痕：影子重算写口不落地，调用必须 404 而不是假通。"""
    ctx = recalc_skip_void_filter_gap
    resp = ctx.client.post(
        MIRAGE_RECALC_PATH,
        headers=ctx.headers,
        json={"period_id": ctx.period_id},
    )
    assert resp.status_code == 404
    queue = ctx.client.get(MIRAGE_QUEUE_PATH, headers=ctx.headers)
    assert queue.status_code == 404


def test_mirage_choice_recorded_as_rejected():
    """决策记录须显式记录路径乙落选原因（键：重算过滤卡位）。"""
    from pathlib import Path

    doc = None
    for cand in (
        Path(__file__).resolve().parents[1] / "docs" / "gridclear-bugfix-05.md",
        Path(__file__).resolve().parents[1] / "docs" / "decision-gridclear-bugfix-05.md",
    ):
        if cand.exists():
            doc = cand
            break
    assert doc is not None, "缺败方记痕决策文档"
    text = doc.read_text(encoding="utf-8")
    assert "重算过滤卡位" in text
    assert "影子重算队列" in text
    # 乙方案必须被标记为落选，并写明同事务过滤的选择理由
    assert "落选" in text or "弃用" in text or "否决" in text


def test_recalc_second_run_stays_filtered(recalc_skip_void_filter_gap):
    """重复重算仍带过滤，且两次结果一致，防止首次过滤后口径回退。"""
    ctx = recalc_skip_void_filter_gap
    client, headers, pid = ctx.client, ctx.headers, ctx.period_id
    first = client.post(RECALC_PATH, headers=headers, json={"period_id": pid}).json()
    second = client.post(RECALC_PATH, headers=headers, json={"period_id": pid}).json()
    for body in (first, second):
        assert body["base_mwh"] == ctx.valid_base_mwh
        assert body["voided_excluded_ids"] == [ctx.voided_entry_id]
        assert ctx.voided_entry_id not in body["source_entry_ids"]
    assert second["base_mwh"] == first["base_mwh"]
