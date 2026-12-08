"""Durable image identity shared by the fixed worker and Web result reader."""
from app.telegram_request_identity import execution_record_id

WORKSPACE_IMAGE = "web_workspace_image.v1"


def run_id(owner_id, request_key):
    return execution_record_id(WORKSPACE_IMAGE, owner_id, request_key)


def storage_scope(scope):
    return f"brenvio:web-image:v1:{scope['org_id']}:{scope['project_id']}:{scope['owner_id']}"
