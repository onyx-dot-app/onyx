from onyx.background.celery.apps import app_base
from onyx.background.celery.apps.light import celery_app

celery_app.autodiscover_tasks(
    app_base.filter_task_modules(
        [
            "ee.onyx.background.celery.tasks.doc_permission_syncing",
            "ee.onyx.background.celery.tasks.external_group_syncing",
            "ee.onyx.background.celery.tasks.ttl_management",
            "ee.onyx.background.celery.tasks.log_export",
            "ee.onyx.background.celery.tasks.tenant_delete",
            "ee.onyx.background.celery.tasks.playground_emails",
            "ee.onyx.background.celery.tasks.personal_index",
        ]
    )
)
