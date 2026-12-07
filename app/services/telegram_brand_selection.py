"""A persistent Telegram preference scoped to one live cross-account grant."""
from dataclasses import dataclass
from functools import partial
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.db import AsyncSessionLocal
from app.llm.provider_admission import provider_admission
from app.models import LinkedTelegramBrandSelection, Organization, PrincipalTelegramBrandSelection, Project, ProjectBrand, User
from app.services import organizations
from app.services.identity_service import IdentityService
from app.services.telegram_onboarding import missing_brand_steps
from app.telegram_brand_dto import WebBrandChoice, WebBrandChoices

PAGE_SIZE = 10


class SelectionUnavailable(ValueError):
    pass


@dataclass(frozen=True)
class BrandAccess:
    owner_id: int
    proof_key: str
    link_id: UUID | None = None


@dataclass(frozen=True)
class SelectedBrandContext:
    reference: dict
    fields: dict


def generation_enabled():
    return (settings.WEB_API_ENABLED and settings.WEB_EMAIL_AUTH_ENABLED and settings.WEB_ACCOUNT_LINKING_ENABLED
            and settings.WEB_TELEGRAM_BRAND_SELECTION_ENABLED and settings.WEB_TELEGRAM_BRAND_GENERATION_ENABLED)


def trusted_provider():
    return settings.OPENAI_BASE_URL.rstrip("/") == "https://api.openai.com/v1"


async def require_generation_reference(db, actor, reference):
    current = await generation_context(db, actor)
    if (current.reference if current else None) != reference:
        raise SelectionUnavailable()
    if reference is not None and not trusted_provider():
        raise SelectionUnavailable()
    return current


async def _recheck_generation_reference(sessions, actor, reference):
    async with sessions() as db:
        await require_generation_reference(db, actor, reference)


def selected_brand_provider(actor, reference, *, sessions=AsyncSessionLocal):
    check = partial(_recheck_generation_reference, sessions, actor, reference) if reference is not None else None
    return provider_admission(check)


async def access(db, actor):
    from app.services import account_linking, email_attachment, telegram_attachment

    link = await account_linking.linked_web_grant(db, actor)
    if link is not None:
        return BrandAccess(link.email_user_id, f"link:{link.id}", link.id)
    owner = await IdentityService.resolve_telegram_user_id(db, actor)
    if owner is None:
        return None
    if telegram_attachment.enabled():
        first = await telegram_attachment.record(db, owner, lock="share")
        if first is not None and first.revoked_at is None and first.telegram_id == actor:
            return BrandAccess(owner, f"actor:{first.activated_at.isoformat()}")
    if settings.WEB_EMAIL_ATTACHMENT_ENABLED and (email := await email_attachment.attached_email(db, owner, lock=True)):
        return BrandAccess(owner, f"email:{email.id}")
    return None


async def grant(db, actor):
    scope = await access(db, actor)
    if scope is None:
        raise SelectionUnavailable()
    return scope


async def preference(db, scope):
    if scope.link_id is not None:
        return await db.get(LinkedTelegramBrandSelection, scope.link_id)
    row = await db.get(PrincipalTelegramBrandSelection, scope.owner_id)
    return row if row is not None and row.proof_key == scope.proof_key else None


def allowed_projects(owner_id):
    personal = organizations.active_query(owner_id).with_only_columns(Organization.id).where(
        Organization.kind == "personal", Organization.personal_user_id == owner_id,
    )
    return select(Project, ProjectBrand).join(ProjectBrand).where(
        Project.org_id.in_(personal), Project.status == "active",
    )


def describe(project, brand):
    return WebBrandChoice(project_id=project.id, name=project.name, brand_name=brand.brand_name,
                          brand_version=brand.version, ready=not missing_brand_steps(brand))


async def list_choices(db, actor, offset):
    scope = await grant(db, actor)
    rows = (await db.execute(allowed_projects(scope.owner_id)
                            .order_by(Project.name, Project.id).offset(offset).limit(PAGE_SIZE + 1))).all()
    selected = await preference(db, scope)
    selected_id = None
    if selected is not None:
        row = (await db.execute(allowed_projects(scope.owner_id)
                                .where(Project.id == selected.project_id))).one_or_none()
        if row is not None and not missing_brand_steps(row.ProjectBrand):
            selected_id = selected.project_id
    owner = await db.get(User, scope.owner_id)
    name = " ".join((owner.first_name or owner.username or "").split())[:120] if owner is not None else None
    return WebBrandChoices(account_name=name or None,
                           items=[describe(p, b) for p, b in rows[:PAGE_SIZE]], selected_project_id=selected_id,
                           next_offset=offset + PAGE_SIZE if len(rows) > PAGE_SIZE and offset < 10000 else None)


async def preview(db, actor, project_id):
    scope = await grant(db, actor)
    row = (await db.execute(allowed_projects(scope.owner_id).where(Project.id == project_id))).one_or_none()
    if row is None:
        raise SelectionUnavailable()
    return describe(*row)


async def confirm(db, actor, project_id, brand_version):
    scope = await grant(db, actor)
    query = allowed_projects(scope.owner_id).where(Project.id == project_id).with_for_update(
        read=True, of=(Project, ProjectBrand),
    )
    row = (await db.execute(query)).one_or_none()
    if row is None or row.ProjectBrand.version != brand_version or missing_brand_steps(row.ProjectBrand):
        raise SelectionUnavailable()
    # Use an atomic upsert so concurrent choices serialize on this grant.
    if scope.link_id is not None:
        insert_choice = insert(LinkedTelegramBrandSelection).values(link_id=scope.link_id, project_id=project_id)
        await db.execute(insert_choice.on_conflict_do_update(
            index_elements=[LinkedTelegramBrandSelection.link_id], set_={"project_id": project_id},
        ))
    else:
        insert_choice = insert(PrincipalTelegramBrandSelection).values(
            owner_id=scope.owner_id, project_id=project_id, proof_key=scope.proof_key,
        )
        await db.execute(insert_choice.on_conflict_do_update(
            index_elements=[PrincipalTelegramBrandSelection.owner_id],
            set_={"project_id": project_id, "proof_key": scope.proof_key},
        ))
    return describe(*row)


async def clear(db, actor):
    scope = await grant(db, actor)
    if scope.link_id is not None:
        await db.execute(delete(LinkedTelegramBrandSelection).where(LinkedTelegramBrandSelection.link_id == scope.link_id))
    else:
        await db.execute(delete(PrincipalTelegramBrandSelection).where(
            PrincipalTelegramBrandSelection.owner_id == scope.owner_id,
            PrincipalTelegramBrandSelection.proof_key == scope.proof_key,
        ))


async def generation_context(db, actor):
    if not generation_enabled() or (scope := await access(db, actor)) is None:
        return None
    choice = await preference(db, scope)
    if choice is None:
        return None
    row = (await db.execute(allowed_projects(scope.owner_id)
                            .where(Project.id == choice.project_id))).one_or_none()
    if row is None or missing_brand_steps(row.ProjectBrand):
        raise SelectionUnavailable()
    project, brand = row
    return SelectedBrandContext(
        reference={"project_id": str(project.id), "brand_version": brand.version, "proof_key": scope.proof_key},
        fields={
            "product_description": brand.product_description.strip(),
            "audience": brand.audience.strip(),
            "goals": [goal.strip() for goal in brand.goals if isinstance(goal, str) and goal.strip()],
        },
    )
