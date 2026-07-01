from celery import Celery
from celery.signals import worker_process_init
from opentelemetry.instrumentation.celery import CeleryInstrumentor

from sales_intelligence.config import get_settings
from sales_intelligence.observability import configure_logging

celery_app = Celery(
    "sales", broker=get_settings().redis_url, include=["sales_intelligence.workers.tasks"]
)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": 900},
    task_soft_time_limit=270,
    task_time_limit=300,
    timezone="UTC",
    enable_utc=True,
    beat_schedule={
        "dispatch-durable-jobs": {
            "task": "sales.dispatch",
            "schedule": 10.0,
        }
    },
)


@worker_process_init.connect
def configure_worker(**kwargs: object) -> None:
    from sales_intelligence.db import engine
    from sales_intelligence.observability import configure_tracing

    configure_logging()
    configure_tracing(engine)
    if get_settings().otel_exporter_otlp_endpoint:
        CeleryInstrumentor().instrument()
