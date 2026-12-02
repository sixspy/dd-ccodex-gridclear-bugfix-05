"""gridclear-bugfix-05 共享夹具与构造助手。

夹具「重算跳过作废过滤」(recalc_skip_void_filter_gap) 构造的场景：
某时段已有关闸→正式出清→封存→正式结算入账的完整正式累计，
其中一条正式结算键被作废；若考核重算跳过作废过滤，
偏差考核基数就会把该作废键映成有效基数，导致基数虚高。
"""
from __future__ import annotations

import types

import pytest
from fastapi.testclient import TestClient

from app import app
from db import init_db


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", tmp_path / "gc_b05.db")
    init_db()
    return TestClient(app)


def auth(client: TestClient, user: str = "dispatcher", password: str = "grid123") -> dict:
    tok = client.post(
        "/api/login", json={"username": user, "password": password}
    ).json()["token"]
    return {"Authorization": "Bearer " + tok}


def first_period_id(client: TestClient, headers: dict) -> int:
    return client.get("/api/market/periods", headers=headers).json()["items"][0]["id"]


def settle_formal_period(client: TestClient, headers: dict, pid: int) -> dict:
    """关闸→正式出清→封存→正式结算回写，返回 post_formal 响应。"""
    assert client.post(f"/api/gates/{pid}/close", headers=headers).status_code == 200
    run = client.post(
        "/api/clearings/run",
        headers=headers,
        json={"period_id": pid, "run_mode": "formal"},
    ).json()
    assert (
        client.post(
            f"/api/snapshots/{run['snapshot_id']}/seal", headers=headers
        ).status_code
        == 200
    )
    posted = client.post(
        "/api/settlements/post_formal", headers=headers, json={"period_id": pid}
    )
    assert posted.status_code == 200
    return posted.json()


def lock_congestion(client: TestClient, headers: dict, pid: int):
    return client.post(
        f"/api/congestion/{pid}/lock",
        headers=headers,
        json={"remark": "b05重算前置阻塞锁"},
    )


def formal_ledger(client: TestClient, headers: dict, pid: int) -> list[dict]:
    rows = [
        r
        for r in client.get("/api/settlements/ledger", headers=headers).json()["items"]
        if r["period_id"] == pid and r["entry_kind"] == "formal"
    ]
    return sorted(rows, key=lambda r: r["id"])


def sum_energy(rows: list[dict]) -> float:
    return round(sum(float(r["energy_mwh"]) for r in rows), 4)


@pytest.fixture()
def recalc_skip_void_filter_gap(client):
    """夹具「重算跳过作废过滤」：正式累计中混入一条已作废结算键。"""
    headers = auth(client)
    pid = first_period_id(client, headers)
    settle_formal_period(client, headers, pid)
    lock_congestion(client, headers, pid)

    rows = formal_ledger(client, headers, pid)
    assert len(rows) >= 2, "正式结算至少两条才能区分过滤前后基数"
    victim = rows[0]
    void_resp = client.post(
        f"/api/settlements/{victim['id']}/void",
        headers=headers,
        json={"reason": "b05作废结算键"},
    )
    assert void_resp.status_code == 200

    after = formal_ledger(client, headers, pid)
    voided = [r for r in after if int(r.get("voided", 0)) == 1]
    valid = [r for r in after if int(r.get("voided", 0)) == 0]
    assert len(voided) == 1 and voided[0]["id"] == victim["id"]

    yield types.SimpleNamespace(
        client=client,
        headers=headers,
        period_id=pid,
        valid_rows=valid,
        voided_rows=voided,
        valid_base_mwh=sum_energy(valid),
        gross_base_mwh=sum_energy(after),
        voided_entry_id=victim["id"],
    )
