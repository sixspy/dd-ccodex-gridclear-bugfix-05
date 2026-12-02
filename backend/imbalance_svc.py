"""偏差考核：正式入账须先有阻塞锁；重算写口必须带作废过滤（gridclear-bugfix-05）。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher
from db import (
    acquire_recalc_lock,
    congestion_is_locked,
    connect,
    effective_formal_settlements,
    now_iso,
    recalc_lock_key,
    release_recalc_lock,
    voided_formal_settlements,
    write_audit,
)

router = APIRouter(tags=["imbalance"])

# 重算考核单价（元/MWh）：基数口径随有效正式结算，单价固定以便复核
RECALC_PENALTY_RATE_YUAN_PER_MWH = 240.0


class AssessFormalIn(BaseModel):
    period_id: int
    assessed_mwh: float
    penalty_yuan: float


class AssessDraftIn(BaseModel):
    period_id: int
    assessed_mwh: float
    penalty_yuan: float


class RecalcIn(BaseModel):
    period_id: int


@router.get("/api/imbalance/list")
def list_assessments(authorization: AuthHeader):
    from auth import require_user

    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT ia.*, dp.period_code, md.trade_date
               FROM imbalance_assessments ia
               JOIN delivery_periods dp ON dp.id=ia.period_id
               JOIN market_days md ON md.id=dp.market_day_id
               ORDER BY ia.id DESC"""
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/api/imbalance/draft")
def assess_draft(body: AssessDraftIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO imbalance_assessments(period_id,assessed_mwh,penalty_yuan,
               assessment_kind,created_at,created_by)
               VALUES (?,?,?,?,?,?)""",
            (
                body.period_id,
                body.assessed_mwh,
                body.penalty_yuan,
                "draft",
                now_iso(),
                user,
            ),
        )
        write_audit(conn, user, "考核草案", f"period:{body.period_id}", {})
        conn.commit()
    return {"id": cur.lastrowid, "assessment_kind": "draft"}


@router.post("/api/imbalance/assess_formal")
def assess_formal(body: AssessFormalIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        if not congestion_is_locked(conn, body.period_id):
            raise HTTPException(409, "阻塞段未锁定，禁止正式偏差考核入账")
        cur = conn.execute(
            """INSERT INTO imbalance_assessments(period_id,assessed_mwh,penalty_yuan,
               assessment_kind,created_at,created_by)
               VALUES (?,?,?,?,?,?)""",
            (
                body.period_id,
                body.assessed_mwh,
                body.penalty_yuan,
                "formal",
                now_iso(),
                user,
            ),
        )
        write_audit(conn, user, "正式偏差考核", f"period:{body.period_id}", {})
        conn.commit()
    return {"id": cur.lastrowid, "assessment_kind": "formal"}


@router.post("/api/imbalance/recalc")
def recalc_assessment(body: RecalcIn, authorization: AuthHeader):
    """考核重算（路径甲：作废过滤与重算写入同事务）。

    gridclear-bugfix-05：
    1. 阻塞锁前置沿用正式考核；
    2. 先抢「重算过滤卡位」（独立短事务），并发重算仅一个成功，
       卡位失败立即 409 并留争用痕迹；
    3. 重算正文事务里作废过滤条件直接写进 SQL（voided=0），不靠页面勾选；
    4. formal 考核新行与审计留痕在同一事务提交；过滤失败则回滚、
       正式累计无新行，并释放卡位。
    """
    user = require_dispatcher(authorization)
    pid = body.period_id

    # 阶段一：前置校验 + 卡位（独立短事务，并发在主键冲突上即时失败）
    with connect() as lock_conn:
        if not lock_conn.execute(
            "SELECT id FROM delivery_periods WHERE id=?", (pid,)
        ).fetchone():
            raise HTTPException(404, "交割时段不存在")
        if not congestion_is_locked(lock_conn, pid):
            raise HTTPException(409, "阻塞段未锁定，禁止考核重算")
        if not acquire_recalc_lock(lock_conn, pid, user):
            row = lock_conn.execute(
                "SELECT holder FROM recalc_locks WHERE lock_key=?",
                (recalc_lock_key(pid),),
            ).fetchone()
            write_audit(
                lock_conn,
                user,
                "争用失败",
                recalc_lock_key(pid),
                {"holder": row["holder"] if row else None},
            )
            lock_conn.commit()
            raise HTTPException(409, "重算卡位已被占用，禁止并发重算")
        lock_conn.commit()

    # 阶段二：重算正文——作废过滤、formal 新行、审计同一提交
    try:
        with connect() as conn:
            valid_rows = effective_formal_settlements(conn, pid)
            voided_rows = voided_formal_settlements(conn, pid)
            if not valid_rows:
                # 过滤失败则事务失败：正式累计无新行
                raise HTTPException(
                    409,
                    "作废过滤后无有效正式结算键，禁止按虚高基数重算考核",
                )

            base_mwh = round(sum(float(r["energy_mwh"]) for r in valid_rows), 4)
            gross_mwh = round(
                base_mwh + sum(float(r["energy_mwh"]) for r in voided_rows), 4
            )
            penalty_yuan = round(
                base_mwh * RECALC_PENALTY_RATE_YUAN_PER_MWH, 2
            )
            source_ids = [r["id"] for r in valid_rows]
            excluded_ids = [r["id"] for r in voided_rows]

            cur = conn.execute(
                """INSERT INTO imbalance_assessments(period_id,assessed_mwh,penalty_yuan,
                   assessment_kind,created_at,created_by)
                   VALUES (?,?,?,?,?,?)""",
                (pid, base_mwh, penalty_yuan, "formal", now_iso(), user),
            )
            assessment_id = cur.lastrowid

            write_audit(
                conn,
                user,
                "考核重算",
                f"period:{pid}",
                {
                    "assessment_id": assessment_id,
                    "base_mwh": base_mwh,
                    "gross_mwh": gross_mwh,
                    "penalty_yuan": penalty_yuan,
                    "penalty_rate": RECALC_PENALTY_RATE_YUAN_PER_MWH,
                    "source_entry_ids": source_ids,
                    "voided_excluded_ids": excluded_ids,
                    "filter": "entry_kind='formal' AND COALESCE(voided,0)=0",
                },
            )
            conn.commit()
    except Exception:
        # 正文失败：卡位独立释放，考核行随 with 上下文回滚，正式累计零新行
        with connect() as release_conn:
            release_recalc_lock(release_conn, pid, holder=user)
            release_conn.commit()
        raise

    # 正文成功：卡位独立释放（单独短事务，不留死锁）
    with connect() as release_conn:
        release_recalc_lock(release_conn, pid, holder=user)
        release_conn.commit()

    return {
        "assessment_id": assessment_id,
        "assessment_kind": "formal",
        "period_id": pid,
        "base_mwh": base_mwh,
        "gross_mwh": gross_mwh,
        "penalty_yuan": penalty_yuan,
        "penalty_rate": RECALC_PENALTY_RATE_YUAN_PER_MWH,
        "source_entry_ids": source_ids,
        "voided_excluded_ids": excluded_ids,
    }
