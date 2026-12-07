"""Persisted identities shared by idempotent Telegram request entry points."""

import hashlib


CHAT_EXECUTION = "chat_execution.v1"
COPILOT_EXECUTION = "copilot_execution.v1"
IMAGE_WORKFLOW = "telegram_image.v1"


def execution_record_id(namespace: str, owner_id: int, request_key: str) -> str:
    return hashlib.sha256(f"{namespace}:{owner_id}:{request_key}".encode()).hexdigest()


def image_workflow_id(owner_id: int, request_key: str) -> str:
    return execution_record_id(IMAGE_WORKFLOW, owner_id, request_key)[:32]
