"""A persistent Telegram preference scoped to one live cross-account grant."""
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from app.models import LinkedTelegramBrandSelection, Organization, Project, ProjectBrand
from app.services import account_linking, organizations
from app.services.telegram_onboarding import missing_brand_steps
from app.telegram_brand_dto import WebBrandChoice, WebBrandChoices

PAGE_SIZE = 10


class SelectionUnavailable(ValueError):
    pass


async def grant(db, actor):
    link = await account_linking.linked_web_grant(db, actor)
    if link is None:
        raise SelectionUnavailable()
    return link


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
    link = await grant(db, actor)
    rows = (await db.execute(allowed_projects(link.email_user_id)
                            .order_by(Project.name, Project.id).offset(offset).limit(PAGE_SIZE + 1))).all()
    selected = await db.get(LinkedTelegramBrandSelection, link.id)
    selected_id = None
    if selected is not None:
        row = (await db.execute(allowed_projects(link.email_user_id)
                                .where(Project.id == selected.project_id))).one_or_none()
        if row is not None and not missing_brand_steps(row.ProjectBrand):
            selected_id = selected.project_id
    return WebBrandChoices(items=[describe(p, b) for p, b in rows[:PAGE_SIZE]], selected_project_id=selected_id,
                           next_offset=offset + PAGE_SIZE if len(rows) > PAGE_SIZE and offset < 10000 else None)


async def preview(db, actor, project_id):
    link = await grant(db, actor)
    row = (await db.execute(allowed_projects(link.email_user_id).where(Project.id == project_id))).one_or_none()
    if row is None:
        raise SelectionUnavailable()
    return describe(*row)


async def confirm(db, actor, project_id, brand_version):
    link = await grant(db, actor)
    query = allowed_projects(link.email_user_id).where(Project.id == project_id).with_for_update(
        read=True, of=(Project, ProjectBrand),
    )
    row = (await db.execute(query)).one_or_none()
    if row is None or row.ProjectBrand.version != brand_version or missing_brand_steps(row.ProjectBrand):
        raise SelectionUnavailable()
    # Use an atomic upsert so concurrent choices serialize on this grant.
    insert_choice = insert(LinkedTelegramBrandSelection).values(link_id=link.id, project_id=project_id)
    await db.execute(insert_choice.on_conflict_do_update(
        index_elements=[LinkedTelegramBrandSelection.link_id], set_={"project_id": project_id},
    ))
    return describe(*row)


async def clear(db, actor):
    link = await grant(db, actor)
    await db.execute(delete(LinkedTelegramBrandSelection).where(LinkedTelegramBrandSelection.link_id == link.id))
