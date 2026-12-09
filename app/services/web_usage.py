"""Workspace entitlements and durable provider accounting scoped to an organization."""
from datetime import datetime, timedelta, timezone
from functools import partial

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app import web_usage_dto as dto
from app.config import settings
from app.llm.telemetry import safe_label
from app.services.web_billing import has_member_beta, lock_organization_policy
from app.models import (
    OrganizationEntitlement, OrganizationSubscription, Project, ProjectDocument, WorkspaceMessage, WorkspaceProviderUsage,
    WorkspaceResultSnapshot, WorkspaceThread,
)


class UsageDenied(ValueError):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


def _counter(mapping, key):
    value = mapping.get(key) if isinstance(mapping, dict) else None
    return value if type(value) is int and 0 <= value <= 2**31 - 1 else None


def _window(now):
    return now - timedelta(days=1)


async def allowance(db, org_id, user_id):
    policy = await db.get(OrganizationEntitlement, org_id)
    subscription = await db.get(OrganizationSubscription, org_id)
    enabled = (subscription is None or subscription.state == "active") and (policy is None or policy.enabled)
    if enabled and policy is not None and policy.require_member_beta:
        enabled = await has_member_beta(db, org_id, user_id)
    return dto.Allowance(
        plan=subscription.plan if subscription else "beta", access_enabled=enabled,
        subscription_state=subscription.state if subscription else None,
        member_request_limit=settings.WEB_WORKSPACE_DAILY_LIMIT,
        organization_request_limit=policy.daily_requests if policy else None,
        organization_image_limit=policy.daily_images if policy else None,
    )


async def _requests(db, org_id, since):
    images = WorkspaceMessage.input_json["image"].astext.is_not(None)
    row = (await db.execute(select(func.count(), func.count().filter(images))
        .select_from(WorkspaceMessage).join(WorkspaceThread)
        .where(WorkspaceThread.org_id == org_id, WorkspaceMessage.created_at >= since))).one()
    return row[0], row[1]


async def admit_workspace_request(db, org_id, user_id, *, image):
    if settings.WEB_USAGE_ENABLED:
        # Every writer acquires these in actor, then organization order.
        await db.execute(select(func.pg_advisory_xact_lock(684124, user_id)))
        await lock_organization_policy(db, org_id)
    since = _window(datetime.now(timezone.utc))
    recent = await db.scalar(select(func.count()).select_from(WorkspaceMessage).where(
        WorkspaceMessage.author_id == user_id, WorkspaceMessage.created_at >= since,
    ))
    if recent >= settings.WEB_WORKSPACE_DAILY_LIMIT:
        raise UsageDenied(429, "quota_exceeded")
    if not settings.WEB_USAGE_ENABLED:
        return
    policy = await allowance(db, org_id, user_id)
    if not policy.access_enabled:
        raise UsageDenied(403, "feature_disabled")
    if policy.organization_request_limit is None and (not image or policy.organization_image_limit is None):
        return
    requests, images = await _requests(db, org_id, since)
    if ((policy.organization_request_limit is not None and requests >= policy.organization_request_limit)
            or (image and policy.organization_image_limit is not None and images >= policy.organization_image_limit)):
        raise UsageDenied(429, "quota_exceeded")


async def require_paid_dispatch(db, org_id, user_id):
    if settings.WEB_USAGE_ENABLED and not (await allowance(db, org_id, user_id)).access_enabled:
        raise UsageDenied(403, "feature_disabled")


async def reserve(sessions, scope, call_id, kind, model, correlation):
    async with sessions() as db, db.begin():
        if not (await allowance(db, scope.org_id, scope.owner_id)).access_enabled:
            raise UsageDenied(403, "feature_disabled")
        await db.execute(insert(WorkspaceProviderUsage).values(
            call_id=call_id, org_id=scope.org_id, project_id=scope.project_id,
            request_id=scope.message_id, user_id=scope.owner_id,
            kind=kind, requested_model=safe_label(model), run_id=safe_label(correlation.get("run_id")),
            execution_route=safe_label(correlation.get("module_id")),
            execution_id=safe_label(correlation.get("module_execution_id")),
        ).on_conflict_do_nothing(index_elements=[WorkspaceProviderUsage.call_id]))


async def settle(sessions, call_id, status, data, sent, outcome):
    observed = data if isinstance(data, dict) else {}
    usage = observed.get("usage")
    is_image = isinstance(observed.get("data"), list)
    async with sessions() as db, db.begin():
        await db.execute(update(WorkspaceProviderUsage)
            .where(WorkspaceProviderUsage.call_id == call_id, WorkspaceProviderUsage.finished_at.is_(None))
            .values(
                finished_at=datetime.now(timezone.utc), state=outcome if sent else "not_sent",
                http_status=status, actual_model=safe_label(observed.get("model")),
                input_tokens=_counter(usage, "input_tokens"), output_tokens=_counter(usage, "output_tokens"),
                cached_input_tokens=_counter(usage.get("input_tokens_details") if isinstance(usage, dict) else None,
                                             "cached_tokens"),
                image_outputs=len(observed["data"]) if status is not None and 200 <= status < 300 and is_image else None,
            ))


def workspace_usage_hooks(sessions, scope):
    if not settings.WEB_USAGE_ENABLED:
        return None
    return partial(reserve, sessions, scope), partial(settle, sessions)


async def summary(db, org_id, user_id):
    now = datetime.now(timezone.utc)
    since = _window(now)
    requests, image_requests = await _requests(db, org_id, since)
    receipt = WorkspaceProviderUsage
    condition = (receipt.org_id == org_id, receipt.started_at >= since, receipt.state != "not_sent")
    totals = (await db.execute(select(
        func.count(), func.count().filter(receipt.finished_at.is_(None) | (receipt.state == "unknown")),
        func.sum(receipt.image_outputs), func.sum(receipt.input_tokens), func.sum(receipt.output_tokens),
        func.sum(receipt.cached_input_tokens),
    ).where(*condition))).one()
    rows = (await db.execute(select(receipt.actual_model, func.count(), func.sum(receipt.input_tokens),
                                    func.sum(receipt.output_tokens)).where(*condition)
                            .group_by(receipt.actual_model).order_by(func.count().desc(), receipt.actual_model)
                            .limit(50))).all()
    projects = await db.scalar(select(func.count()).select_from(Project)
                               .where(Project.org_id == org_id, Project.created_at >= since))
    documents = await db.scalar(select(func.count()).select_from(ProjectDocument)
                                .where(ProjectDocument.org_id == org_id, ProjectDocument.created_at >= since))
    responses = await db.scalar(select(func.count()).select_from(WorkspaceResultSnapshot)
                                .join(WorkspaceThread, WorkspaceThread.id == WorkspaceResultSnapshot.thread_id)
                                .where(WorkspaceThread.org_id == org_id, WorkspaceResultSnapshot.created_at >= since,
                                       WorkspaceResultSnapshot.state.in_(("completed", "completed_with_limitations"))))
    return dto.Usage(org_id=org_id, since=since, as_of=now, allowance=await allowance(db, org_id, user_id),
                     totals=dto.Totals(requests=requests, image_requests=image_requests, calls=totals[0],
                                       unresolved_calls=totals[1], image_outputs=totals[2],
                                       projects_created=projects, documents_created=documents, responses_saved=responses,
                                       input_tokens=totals[3], output_tokens=totals[4], cached_input_tokens=totals[5]),
                     models=[dto.ModelTotals(model=model, calls=count, input_tokens=inputs, output_tokens=outputs)
                             for model, count, inputs, outputs in rows])
