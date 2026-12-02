#!/usr/bin/env python3
"""race_gc_b05_recalc —— gridclear-bugfix-05 重算卡位并发压测。

场景：某时段正式结算中含一条已作废结算键，另一连接持有重算卡位时，
多线程并发打 /api/imbalance/recalc：
  - 持锁期间所有请求必须 409（抢重算卡位双成不发生）；
  - 卡位释放后串行重算成功，且基数仍剔除作废键；
  - 正式累计行数与过滤后基数全程可复核。

用法：python scripts/race_gc_b05_recalc.py [--rounds N] [--workers N]
退出码非 0 表示发现双成或过滤口径错误。
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402


def _auth(client: TestClient) -> dict:
    tok = client.post(
        "/api/login", json={"username": "dispatcher", "password": "grid123"}
    ).json()["token"]
    return {"Authorization": "Bearer " + tok}


def _build_scenario(client: TestClient, headers: dict) -> dict:
    pid = client.get("/api/market/periods", headers=headers).json()["items"][0]["id"]
    client.post(f"/api/gates/{pid}/close", headers=headers)
    run = client.post(
        "/api/clearings/run",
        headers=headers,
        json={"period_id": pid, "run_mode": "formal"},
    ).json()
    client.post(f"/api/snapshots/{run['snapshot_id']}/seal", headers=headers)
    client.post("/api/settlements/post_formal", headers=headers, json={"period_id": pid})
    client.post(
        f"/api/congestion/{pid}/lock",
        headers=headers,
        json={"remark": "压测前置阻塞锁"},
    )
    ledger = sorted(
        (
            r
            for r in client.get("/api/settlements/ledger", headers=headers).json()["items"]
            if r["period_id"] == pid and r["entry_kind"] == "formal"
        ),
        key=lambda r: r["id"],
    )
    victim = ledger[0]
    client.post(
        f"/api/settlements/{victim['id']}/void",
        headers=headers,
        json={"reason": "压测作废键"},
    )
    valid = [r for r in ledger if r["id"] != victim["id"]]
    return {
        "pid": pid,
        "valid_base": round(sum(float(r["energy_mwh"]) for r in valid), 4),
        "voided_id": victim["id"],
    }


def _burst(client: TestClient, headers: dict, pid: int, workers: int) -> list[int]:
    barrier = threading.Barrier(workers)
    statuses: list[int] = []

    def hit():
        barrier.wait()
        resp = client.post(
            "/api/imbalance/recalc", headers=headers, json={"period_id": pid}
        )
        statuses.append(resp.status_code)

    threads = [threading.Thread(target=hit) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return statuses


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    failures: list[str] = []
    for round_no in range(1, args.rounds + 1):
        with tempfile.TemporaryDirectory() as tmp:
            db.DB_PATH = Path(tmp) / "race.db"
            db.init_db()
            client = TestClient(app)
            headers = _auth(client)
            ctx = _build_scenario(client, headers)
            pid = ctx["pid"]

            holder = db.connect()
            holder.execute(
                """INSERT INTO recalc_locks(lock_key,period_id,holder,acquired_at,ttl_seconds)
                   VALUES (?,?,?,?,?)""",
                (db.recalc_lock_key(pid), pid, "race-holder", db.now_iso(), 60),
            )
            holder.commit()

            statuses = _burst(client, headers, pid, args.workers)
            holder.execute(
                "DELETE FROM recalc_locks WHERE lock_key=?",
                (db.recalc_lock_key(pid),),
            )
            holder.commit()
            holder.close()

            if set(statuses) != {409}:
                failures.append(
                    f"round {round_no}: 持锁期出现非409响应 {sorted(statuses)}（疑似双成）"
                )
                continue

            ok = client.post(
                "/api/imbalance/recalc", headers=headers, json={"period_id": pid}
            )
            if ok.status_code != 200:
                failures.append(f"round {round_no}: 释放后重算失败 {ok.status_code}")
                continue
            body = ok.json()
            if body["base_mwh"] != ctx["valid_base"]:
                failures.append(
                    f"round {round_no}: 基数虚高 {body['base_mwh']} != {ctx['valid_base']}"
                )
            if ctx["voided_id"] in body["source_entry_ids"]:
                failures.append(f"round {round_no}: 作废键映成有效基数")
            if body["voided_excluded_ids"] != [ctx["voided_id"]]:
                failures.append(f"round {round_no}: 作废排除清单异常")

            formal = [
                a
                for a in client.get("/api/imbalance/list", headers=headers).json()["items"]
                if a["period_id"] == pid and a["assessment_kind"] == "formal"
            ]
            if len(formal) != 1:
                failures.append(f"round {round_no}: 正式累计行数异常 {len(formal)}")

    print(
        f"race_gc_b05_recalc rounds={args.rounds} workers={args.workers} "
        f"failures={len(failures)}"
    )
    for f in failures:
        print("FAIL", f)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
