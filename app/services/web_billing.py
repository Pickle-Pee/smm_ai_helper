"""Internal beta subscription and access operations for trusted application callers."""
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.models import Membership, OrganizationMemberBetaGrant, OrganizationSubscription


class SubscriptionCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    org_id: UUID
    command_id: UUID
    expected_revision: int = Field(ge=0, lt=2**63 - 1)
    plan: Literal["beta"] = "beta"
    state: Literal["active", "paused", "ended"]


class SubscriptionConflict(ValueError):
    """The command was stale or conflicting."""


async def lock_organization_policy(db, org_id):
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(org_id), 684123))))


async def change_subscription(db, command: SubscriptionCommand) -> OrganizationSubscription:
    await lock_organization_policy(db, command.org_id)
    subscription = await db.get(OrganizationSubscription, command.org_id)
    if subscription is not None and subscription.last_command_id == command.command_id:
        if (subscription.revision, subscription.plan, subscription.state) == (
            command.expected_revision + 1, command.plan, command.state
        ):
            return subscription
        raise SubscriptionConflict("subscription command contents changed")
    if (subscription.revision if subscription is not None else 0) != command.expected_revision:
        raise SubscriptionConflict("subscription revision changed")
    if subscription is None:
        subscription = OrganizationSubscription(org_id=command.org_id)
        db.add(subscription)
    subscription.plan = command.plan
    subscription.state = command.state
    subscription.revision = command.expected_revision + 1
    subscription.last_command_id = command.command_id
    subscription.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return subscription


async def grant_member_beta(db, org_id: UUID, user_id: int) -> None:
    await lock_organization_policy(db, org_id)
    version = await db.scalar(select(Membership.version).where(
        Membership.org_id == org_id, Membership.user_id == user_id, Membership.revoked_at.is_(None),
    ))
    if version is None:
        raise ValueError("active organization membership required")
    await db.execute(insert(OrganizationMemberBetaGrant).values(
        org_id=org_id, user_id=user_id, membership_version=version,
    ).on_conflict_do_update(
        index_elements=[OrganizationMemberBetaGrant.org_id, OrganizationMemberBetaGrant.user_id],
        set_={"membership_version": version},
    ))


async def revoke_member_beta(db, org_id: UUID, user_id: int) -> None:
    await lock_organization_policy(db, org_id)
    await db.execute(delete(OrganizationMemberBetaGrant).where(
        OrganizationMemberBetaGrant.org_id == org_id, OrganizationMemberBetaGrant.user_id == user_id,
    ))


async def has_member_beta(db, org_id, user_id) -> bool:
    return bool(await db.scalar(select(Membership.user_id).join(OrganizationMemberBetaGrant,
        (OrganizationMemberBetaGrant.org_id == Membership.org_id)
        & (OrganizationMemberBetaGrant.user_id == Membership.user_id)
        & (OrganizationMemberBetaGrant.membership_version == Membership.version),
    ).where(Membership.org_id == org_id, Membership.user_id == user_id, Membership.revoked_at.is_(None))))
