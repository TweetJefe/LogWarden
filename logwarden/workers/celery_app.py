from celery import Celery

from logwarden.core.config import Settings

app = Celery(
    "logwarden", broker=Settings().redis_url, include=["logwarden.workers.tasks"],
)
app.conf.update(
    task_default_queue="logwarden",
    task_ignore_result=True,
    worker_prefetch_multiplier=1,
    beat_schedule={
        "process-requested-investigation": {
            "task": "logwarden.process_next_investigation",
            "schedule": 2.0,
            "options": {"expires": 5},
        },
    },
)
