"""Redis key names shared by runtime clients and the deployment ACL."""

FIXED_WAKEUP_KEY = "smm:marketing:wakeups:v1"
GRAPH_WAKEUP_KEY = "smm:orchestration:wakeups:v1"
EMAIL_WAKEUP_KEY = "brenvio:email-delivery:wakeups:v1"
STAGING_BUDGET_KEY = "brenvio:w2:provider-budget:v1"
EMAIL_AUTH_PREFIX = "brenvio:email-auth:v2:"
TELEGRAM_CONFIRM_PREFIX = "brenvio:confirm:"
