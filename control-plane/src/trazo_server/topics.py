"""Bus stream and consumer-group names — the single source of truth so the
ingest API (publisher) and the workers (consumers) never drift apart on
naming. The dead-letter stream is ``EVENTS_STREAM + ":dlq"``.
"""

EVENTS_STREAM = "trazo:events"
STORE_WORKER_GROUP = "store-worker"
DETECTOR_WORKER_GROUP = "detector-worker"
