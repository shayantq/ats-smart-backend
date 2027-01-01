"""Personal ledger. Call inside the referral transaction with staff(cap='employee')."""

from datetime import datetime
from typing import Literal, TypedDict
from uuid import UUID

from app.core.referrals import rows, require

Progress = Literal[
    "pending",
    "accepted",
    "declined",
    "expired",
    "revoked",
    "attributed",
    "applied",
    "interview",
    "offer",
    "hired",
    "rejected",
    "void",
]
RewardStage = Literal["pending", "eligible", "approved", "paid", "cancelled"]
PAGE = 15


async def personal_summary(db, args):
    # One statement snapshot. No joins between independent collections of facts.
    result = await rows(
        db,
        """
      SELECT
        (SELECT count(*) FROM referral_requests WHERE tenant_id=:t AND actor=:u AND kind='direct') AS direct,
        (SELECT count(*) FROM referral_requests WHERE tenant_id=:t AND actor=:u
          AND kind IN ('direct','link') AND registered) AS registrations,
        (SELECT coalesce(sum(clicks),0)::bigint FROM referral_links WHERE tenant_id=:t AND employee_id=:u) AS clicks,
        count(*) AS applications, count(*) FILTER (WHERE r.state='hired') AS hires,
        (SELECT jsonb_agg(to_jsonb(g) ORDER BY currency,state) FROM (
            SELECT currency,state,sum(amount)::text AS amount,count(*) AS count
            FROM referral_rewards WHERE tenant_id=:t AND employee_id=:u GROUP BY currency,state
        ) g) AS totals
      FROM referrals r JOIN referral_decisions d ON d.referral_id=r.id AND d.tenant_id=r.tenant_id
      WHERE r.tenant_id=:t AND r.employee_id=:u AND d.reason='verified' AND r.state<>'void'
    """,
        **args,
    )
    return result[0]


class PersonalPage(TypedDict):
    items: list[dict[str, object]]
    next: str | None


async def personal_page(db, args, q, stage, reward, paid_view, kind, sort, cursor) -> PersonalPage:
    stamp = key = None
    if cursor:
        try:
            raw, uid = cursor.split("|")
            stamp, key = datetime.fromisoformat(raw), UUID(uid)
            require(stamp.tzinfo, "زمان نامعتبر است.", 422)
        except ValueError:
            require(False, "نشانگر صفحه نامعتبر است.", 422)
    direction, op = ("ASC", ">") if sort == "oldest" else ("DESC", "<")
    # Stable request identity even after attribution. Exclude the linked request
    # from the second branch by construction. Enrich only the bounded page.
    data = await rows(
        db,
        f"""
    WITH feed AS (
      SELECT coalesce(q.id,r.id) AS id,coalesce(q.created_at,r.created_at) AS created_at,
        r.id AS rid,r.job_id,r.state,
        coalesce(q.kind,CASE WHEN r.link_id IS NULL THEN 'referral' ELSE 'link' END) AS kind,
        q.answered_at,q.registered,NULL::text AS delivery
      FROM referrals r
      LEFT JOIN referral_decisions d ON d.tenant_id=r.tenant_id AND d.referral_id=r.id
      LEFT JOIN referral_requests q ON q.id=d.request_id AND q.tenant_id=r.tenant_id AND q.actor=r.employee_id
      WHERE r.tenant_id=:t AND r.employee_id=:u
      UNION ALL
      SELECT q.id,q.created_at,NULL,q.job_id,
        CASE WHEN q.state='pending' AND q.expires_at<=now() THEN 'expired' ELSE q.state END,
        q.kind,q.answered_at,q.registered,q.delivery
      FROM referral_requests q WHERE q.tenant_id=:t AND q.actor=:u AND q.kind='direct'
        AND NOT EXISTS (SELECT FROM referral_decisions d WHERE d.tenant_id=:t AND d.request_id=q.id
                        AND d.referral_id IS NOT NULL)
    ), page AS MATERIALIZED (
      SELECT f.*,j.title,w.id AS wid,w.amount::text AS amount,w.currency,w.state AS reward,
        w.due_at,w.hired_at,w.eligible_at,
        greatest(0,ceil(extract(epoch FROM w.due_at-statement_timestamp())/86400))::int AS days
      FROM feed f JOIN jobs j ON j.tenant_id=:t AND j.id=f.job_id
      LEFT JOIN referral_rewards w ON w.tenant_id=:t AND w.employee_id=:u AND w.referral_id=f.rid
      WHERE (NOT :only_rewards OR w.id IS NOT NULL)
        AND (CAST(:stage AS text) IS NULL OR f.state=:stage)
        AND (CAST(:kind AS text) IS NULL OR f.kind=:kind)
        AND (CAST(:reward AS text) IS NULL OR w.state=:reward)
        AND (:q='' OR strpos(lower(j.title),lower(:q))>0 OR starts_with(f.id::text,lower(:q)))
        AND (CAST(:stamp AS timestamptz) IS NULL OR (f.created_at,f.id) {op} (:stamp,CAST(:key AS uuid)))
      ORDER BY f.created_at {direction},f.id {direction} LIMIT :size
    )
    SELECT x.id,x.title,x.state,x.created_at,x.kind,x.answered_at,x.registered,x.delivery,
      x.amount,x.currency,x.reward,x.hired_at,x.due_at,x.days,x.eligible_at,p.paid_at,
      (SELECT max(a.created_at) FROM referral_actions a WHERE a.tenant_id=:t AND a.reward_id=x.wid
       AND a.action='confirm' AND a.created_at>=x.due_at AND
       (x.eligible_at IS NOT NULL OR EXISTS(SELECT FROM referral_checks c
        WHERE c.tenant_id=a.tenant_id AND c.reward_id=a.reward_id AND c.operation_id=a.operation_id))) AS confirmed_at,
      (SELECT jsonb_agg(jsonb_build_object('kind',e.kind,'at',e.created_at,
        'notice',n.id,'read',n.is_read,'notified_at',n.created_at) ORDER BY e.created_at,e.id)
       FROM referral_events e
       LEFT JOIN referral_outbox o ON o.event_id=e.id AND o.tenant_id=e.tenant_id AND o.channel='in_app'
       LEFT JOIN notifications n ON n.id=o.id AND n.user_id=:u AND n.category='referral'
       WHERE e.tenant_id=:t AND e.referral_id=x.rid) AS events
    FROM page x LEFT JOIN referral_payments p ON p.tenant_id=:t AND p.reward_id=x.wid
    ORDER BY x.created_at {direction},x.id {direction}
    """,
        **args,
        q=q.strip(),
        stage=stage,
        reward=reward,
        kind=kind,
        only_rewards=paid_view,
        stamp=stamp,
        key=key,
        size=PAGE + 1,
    )
    next_page = None
    if len(data) > PAGE:
        last = data[PAGE - 1]
        next_page = f"{last['created_at'].isoformat()}|{last['id']}"
    return {"items": data[:PAGE], "next": next_page}
