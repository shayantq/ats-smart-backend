"""Reward commands run under the existing referral authorization boundary."""

from datetime import date
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.core.invitations import one
from app.core.referrals import MANAGERS, CONFLICT, require, transaction, staff, audit, rows
from app.routers.referrals import Actor, DB, private

router = APIRouter(prefix="/referrals", tags=["referrals"], dependencies=[Depends(private)])
FINANCE = {"paid", "disputed", "reconciled"}


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_state: Literal["pending", "eligible", "approved", "paid"] | None = None
    expected_actions: int | None = Field(default=None, ge=0)
    operation_id: UUID
    status: Literal["confirm", "terminated", "approved", "paid", "cancelled", "disputed", "reconciled"]
    reason: str | None = Field(default=None, min_length=3, max_length=300)
    reference: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/-]{3,127}$")
    confirmed: Literal[True]


async def change(db, user, referral_id, body):
    action = body.status
    args = await staff(db, user, cap="finance") if action in FINANCE else await staff(db, user, MANAGERS)
    require((action == "paid") == bool(body.reference), "شناسهٔ پرداخت فقط هنگام ثبت پرداخت لازم است.", 422)
    require(
        action not in ("terminated", "cancelled", "disputed", "reconciled") or body.reason, "توضیح الزامی است.", 422
    )
    args.update(
        r=referral_id,
        op=body.operation_id,
        action=action,
        reason=body.reason,
        reference=body.reference.upper() if body.reference else None,
    )
    w = await one(
        db,
        """SELECT w.id,w.state,w.employee_id,w.approved_by,w.due_at<=clock_timestamp() AS ready
       FROM referral_rewards w JOIN referral_milestones m ON m.tenant_id=w.tenant_id AND m.history_id=w.hire_event_id
       WHERE w.tenant_id=:t AND w.referral_id=:r AND m.stage='hired' FOR UPDATE OF w""",
        **args,
    )
    require(w, "پاداش یافت نشد.", 404)
    require(w.employee_id != user.id)
    args["w"] = w.id
    previous = await one(db, "SELECT * FROM referral_actions WHERE tenant_id=:t AND operation_id=:op", **args)
    if previous:
        require(
            (previous.reward_id, previous.actor, previous.action, previous.reason, previous.reference)
            == (w.id, user.id, action, body.reason, args["reference"]),
            CONFLICT,
            409,
        )
        return dict(state=w.state, replayed=True)
    if body.expected_state is not None:
        require(w.state == body.expected_state, CONFLICT, 409)
    if body.expected_actions is not None:
        count = await db.scalar(text("SELECT count(*) FROM referral_actions WHERE tenant_id=:t AND reward_id=:w"), args)
        require(count == body.expected_actions, CONFLICT, 409)
    if action == "confirm":
        require(w.state == "pending" and w.ready, "دوره هنوز تمام نشده یا وضعیت تغییر کرده است.", 409)
    elif action == "approved":
        require(w.state == "eligible", CONFLICT, 409)
    elif action == "paid":
        require(w.state == "approved", CONFLICT, 409)
        require(w.approved_by != user.id, "ثبت پرداخت باید توسط شخص دیگری انجام شود.")
    elif action in ("disputed", "reconciled"):
        require(w.state == "paid", CONFLICT, 409)
        last = await db.scalar(
            text(
                """SELECT action FROM referral_actions WHERE tenant_id=:t AND reward_id=:w
           AND action IN ('disputed','reconciled') ORDER BY created_at DESC,operation_id DESC LIMIT 1"""
            ),
            args,
        )
        require(last != action, CONFLICT, 409)
    else:
        require(w.state in ("pending", "eligible", "approved"), CONFLICT, 409)
    await db.execute(
        text(
            """INSERT INTO referral_actions(tenant_id,reward_id,actor,operation_id,action,reason,reference)
       VALUES(:t,:w,:u,:op,:action,:reason,:reference)"""
        ),
        args,
    )
    if action == "confirm":
        await db.execute(text("INSERT INTO referral_checks(tenant_id,reward_id,operation_id) VALUES(:t,:w,:op)"), args)
    elif action == "paid":
        await db.execute(
            text(
                """INSERT INTO referral_payments(tenant_id,reward_id,recorded_by,operation_id,reference,paid_at)
           VALUES(:t,:w,:u,:op,:reference,clock_timestamp())"""
            ),
            args,
        )
    elif action in ("approved", "terminated", "cancelled"):
        await db.execute(
            text(
                """UPDATE referral_rewards SET state=:target,actor_id=:u,operation_id=:op,reason=:reason
          WHERE id=:w AND tenant_id=:t AND state=:old"""
            ),
            dict(args, target="approved" if action == "approved" else "cancelled", old=w.state),
        )
        await db.execute(text("DELETE FROM referral_checks WHERE tenant_id=:t AND reward_id=:w"), args)
    audit(db, user.tenant_id, user.id, w.id, "reward_" + action)
    return dict(
        state=await db.scalar(text("SELECT state FROM referral_rewards WHERE tenant_id=:t AND id=:w"), args),
        replayed=False,
    )


@router.put("/{referral_id}/reward-status/")
async def reward_status(referral_id: UUID, body: Command, db: DB, user: Actor):
    async with transaction(db):
        return await change(db, user, referral_id, body)


@router.get("/rewards/")
async def rewards(
    db: DB,
    user: Actor,
    offset: int = Query(0, ge=0, le=2147483647),
    state: Literal["pending", "eligible", "approved", "paid", "cancelled"] | None = None,
):
    async with transaction(db):
        args = await staff(db, user)
        caps = set(
            await db.scalars(
                text(
                    """SELECT capability FROM referral_grants WHERE tenant_id=:t
             AND user_id=:u AND revoked_at IS NULL FOR SHARE"""
                ),
                args,
            )
        )
        manager = user.role in MANAGERS
        finance = "finance" in caps
        require(manager or finance or "employee" in caps)
        args.update(manager=manager, finance=finance, all_rows=manager or finance, off=offset, state=state)
        items = await rows(
            db,
            """SELECT w.referral_id,w.state,
          CASE WHEN :all_rows THEN (SELECT count(*) FROM referral_actions a
             WHERE a.tenant_id=:t AND a.reward_id=w.id) END AS action_count,
          CASE WHEN :all_rows THEN u.email END AS employee,w.employee_id=:u AS own,w.currency,w.amount::text AS amount,
          w.hired_at,w.due_at,w.due_at<=clock_timestamp() AS ready,w.approved_by=:u AS approved_by_me,
          c.operation_id IS NOT NULL AS checking,CASE WHEN :finance THEN p.reference END AS reference,
          CASE WHEN :manager THEN f.application_id END AS application_id,
          CASE WHEN :all_rows THEN w.employee_id END AS employee_id,
          (SELECT jsonb_agg(jsonb_build_object('state',h.state,'at',h.created_at) ORDER BY h.created_at)
            FROM referral_reward_history h WHERE h.tenant_id=:t AND h.reward_id=w.id) AS history,
          (SELECT jsonb_agg(jsonb_build_object('operation_id',a.operation_id,'action',a.action,
           'at',a.created_at,'reason',a.reason,'actor',a.actor)
           ORDER BY a.created_at DESC,a.operation_id DESC) FROM referral_actions a
           WHERE a.tenant_id=:t AND a.reward_id=w.id AND
           (CASE WHEN a.action IN ('paid','disputed','reconciled') THEN :finance ELSE :manager END)) AS actions
          FROM referral_rewards w JOIN referrals f ON f.id=w.referral_id AND f.tenant_id=w.tenant_id
          JOIN users u ON u.tenant_id=w.tenant_id AND u.id=w.employee_id
          LEFT JOIN referral_checks c ON c.tenant_id=w.tenant_id AND c.reward_id=w.id
          LEFT JOIN referral_payments p ON p.tenant_id=w.tenant_id AND p.reward_id=w.id
          WHERE w.tenant_id=:t AND (:all_rows OR w.employee_id=:u) AND (CAST(:state AS text) IS NULL OR w.state=:state)
          ORDER BY w.due_at DESC,w.id LIMIT 51 OFFSET :off""",
            **args,
        )
        totals = await rows(
            db,
            """SELECT currency,state,sum(amount)::text AS total,count(*) AS count
            FROM referral_rewards WHERE tenant_id=:t AND (:all_rows OR employee_id=:u)
            GROUP BY currency,state ORDER BY currency,state""",
            **args,
        )
        audit(db, user.tenant_id, user.id, user.tenant_id, "reward_read")
        return dict(items=items[:50], more=len(items) > 50, totals=totals, manager=manager, finance=finance)


@router.get("/leaderboard/")
async def leaderboard(db: DB, user: Actor, start: date | None = None, end: date | None = None):
    require(not start or not end or start <= end, "بازهٔ تاریخ نامعتبر است.", 422)
    async with transaction(db):
        manager = user.role in MANAGERS
        args = await staff(db, user, cap=None if manager else "employee")
        result = await rows(
            db,
            """WITH scores AS (
          SELECT f.employee_id,count(*) AS referrals,count(*) FILTER(WHERE f.state='hired') AS hires,
           count(*) FILTER(WHERE f.state='rejected') AS closed
          FROM referrals f JOIN referral_decisions d ON d.tenant_id=f.tenant_id AND d.referral_id=f.id
          WHERE f.tenant_id=:t AND f.state<>'void' AND d.reason='verified'
          AND (CAST(:start AS date) IS NULL OR f.created_at>=CAST(:start AS date)::timestamp AT TIME ZONE 'UTC')
          AND (CAST(:end AS date) IS NULL OR f.created_at<(CAST(:end AS date)+1)::timestamp AT TIME ZONE 'UTC')
          GROUP BY f.employee_id
        ), ranked AS (SELECT *,dense_rank() OVER(ORDER BY hires DESC,referrals DESC) AS position,
          sum(referrals) OVER()::bigint AS volume,sum(hires) OVER()::bigint AS hired
          FROM scores)
        SELECT position,employee_id=:u AS own,CASE WHEN :manager THEN employee_id END AS employee_id,
            CASE WHEN :manager THEN (SELECT email FROM users WHERE tenant_id=:t AND id=ranked.employee_id)
            END AS employee,referrals,hires,closed,volume,hired FROM ranked WHERE position<=10 OR employee_id=:u
            ORDER BY position,employee_id""",
            **args,
            manager=manager,
            start=start,
            end=end,
        )
        audit(db, user.tenant_id, user.id, user.tenant_id, "leaderboard")
        return result
