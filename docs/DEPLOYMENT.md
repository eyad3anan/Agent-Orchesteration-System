# DEPLOYMENT: Infrastructure & production runbook

> Real patient data needs paid tiers (the Gemini free tier may use prompts to improve Google products), a HIPAA-eligible host, signed BAAs with the cloud provider **and** with each LLM vendor, encryption at rest and in transit, and access logging. Until those exist, run with **synthetic data only**.

## 1. Services
| Service | Image | Replicas | Notes |
|---|---|---|---|
| `api` | app image, `uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --workers 2` | 2+ | stateless |
| `worker` | app image, `celery -A app.workers.celery_app worker -l info -c 4 -Q graph` | 2+ | prefork pool on Linux |
| `beat` | app image, `celery -A app.workers.celery_app beat` | **exactly 1** | sweeper, purge, SLA watch |
| `frontend` | app image, `streamlit run frontend/streamlit_app.py --server.port 8501` | 1+ | |
| `flower` | `mher/flower` | 1 | behind auth, internal only |
| `postgres` | `postgres:16` | 1 (managed DB preferred) | |
| `redis` | `redis:7` | 1 (managed preferred) | AOF on |
| `chroma` | `chromadb/chroma` | 1 | persistent volume |

## 2. Production Docker Compose (key settings)
The real file is `docker-compose.prod.yml` (secrets template: `.env.prod.example`). It adds a one-off `migrate` service that runs before api/worker/beat start, memory limits on every service, an internal-only `data` network for Postgres/Redis/Chroma, and Flower published on `127.0.0.1:5555` only, behind basic auth. Excerpt:
```yaml
services:
  postgres:
    image: postgres:16
    environment: [POSTGRES_DB=careflow, POSTGRES_USER=careflow]
    env_file: .env.prod
    volumes: [pgdata:/var/lib/postgresql/data]
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U careflow"], interval: 10s, retries: 5 }
    restart: unless-stopped

  redis:
    image: redis:7
    command: ["redis-server", "--appendonly", "yes", "--appendfsync", "everysec", "--maxmemory-policy", "noeviction"]
    volumes: [redisdata:/data]
    healthcheck: { test: ["CMD", "redis-cli", "ping"], interval: 10s }
    restart: unless-stopped

  chroma:
    image: chromadb/chroma
    volumes: [chromadata:/data]
    restart: unless-stopped

  worker:
    build: .
    command: celery -A app.workers.celery_app worker -l info -c 4 -Q graph --max-tasks-per-child 200
    env_file: .env.prod
    depends_on: { postgres: { condition: service_healthy }, redis: { condition: service_healthy } }
    deploy: { replicas: 2, resources: { limits: { memory: 1g } } }
    stop_grace_period: 300s   # let in-flight graph steps finish
    restart: unless-stopped

volumes: { pgdata: {}, redisdata: {}, chromadata: {} }
```
`noeviction` matters: Redis must never silently drop queued tasks or event buffers.

Only `api` (behind a TLS reverse proxy) and `frontend` are exposed. Postgres, Redis, Chroma, and Flower sit on an internal network only.

## 3. Environment & secrets
- `.env.example` is committed. `.env` / `.env.prod` are **never** committed.
- In the cloud, use the platform secret manager (AWS Secrets Manager / GCP Secret Manager / Azure Key Vault) and inject secrets as env vars at runtime.
- `app/config.py` validates at startup and fails fast on missing keys or on `PHI_REDACTION_ENABLED=false` outside local.
- Rotate the LLM keys and both API keys every 90 days. Rotation means updating the secret and doing a rolling restart of api/worker.
- Production-only vars: `ENV=prod`, `LOG_LEVEL=info`, `SENTRY_DSN` (optional), `ALLOWED_ORIGINS`.

## 4. Celery configuration & scaling
```python
task_acks_late = True
task_reject_on_worker_lost = True
worker_prefetch_multiplier = 1  # graph runs are long; don't hoard
task_time_limit = 300
task_soft_time_limit = 240
broker_transport_options = {"visibility_timeout": 3600}
task_routes = {"app.workers.tasks.*": {"queue": "graph"}}
```
- Scale on queue depth: add a worker replica when `graph` queue length > 10 for 2 minutes. Each worker uses concurrency 4, and LLM I/O dominates.
- Watch provider rate limits. Concurrency × replicas × calls-per-step must stay under the RPM limits. On the **free tiers** (Groq ≈ 30 RPM / 1,000 RPD on gpt-oss-120b; Gemini limits shown at https://aistudio.google.com/rate-limit) run **one worker at concurrency 1–2**, and keep `app/llm/clients.py`'s per-provider token-bucket limiter on. A 429 triggers backoff and then the other provider.
- Windows dev only: `--pool=solo`.

## 5. Redis persistence
- AOF `everysec` (lose at most ~1 s of data). Optional RDB snapshot every 15 min for backups.
- Redis holds the broker, results (TTL 24 h), event streams (`MAXLEN ~500` per thread, `EXPIRE` 24 h after `done`), and the seq counters. None of it is the source of truth; Postgres is.

## 6. Backups
- Postgres: daily full + WAL/PITR (managed DB) and a weekly restore test.
- Chroma: nightly volume snapshot. Guidelines can be rebuilt with `seed_knowledge`, but patient memory cannot, so back it up.

## 7. Deploy procedure
Local dry-run of this procedure (needs ~7 GB of free disk while the image builds; not yet completed end to end):
```bash
cp .env.prod.example .env.prod   # fill in every value
docker compose -p careflow-prod --env-file .env.prod -f docker-compose.prod.yml up -d --build
docker compose -p careflow-prod --env-file .env.prod -f docker-compose.prod.yml run --rm worker python -m app.memory.seed_knowledge
curl localhost:8000/health
docker compose -p careflow-prod --env-file .env.prod -f docker-compose.prod.yml down      # add -v to wipe the volumes
```
1. CI green (lint, unit, integration). Evals pass if prompts or models changed.
2. Build and tag the image `careflow:<git-sha>`.
3. `alembic upgrade head` (one-off job) **before** the new code rolls out. Migrations must be backward compatible.
4. Rolling restart: workers first (graceful, `stop_grace_period`), then api, then frontend.
5. Smoke test: `GET /health`, then run one synthetic case to the first approval.
6. Rollback: redeploy the previous tag. Checkpoints are forward compatible as long as `AgentState` only gained optional keys.

## 8. Troubleshooting
| Symptom | Likely cause | Fix |
|---|---|---|
| Approval recorded but thread never resumed | Enqueue failed after the decision | `sweep_orphans` re-enqueues `resume_graph` for it after 10 min (idempotent) |
| Tasks stuck `queued` | No worker consuming `graph`, or broker URL mismatch | `celery -A app.workers.celery_app inspect active_queues`; check `REDIS_URL` on api vs worker |
| Task lost after a worker crash | With the Redis broker an unacked task comes back only after `visibility_timeout` (3600 s) | Wait, or restart the worker (a warm shutdown re-queues); the Phase 9 `orphan_sweeper` reports these |
| Tasks stuck `running` forever | Worker killed without redelivery, or a hung LLM call | Check Flower. `sweep_orphans` (beat, every 5 min, `app/workers/maintenance.py`) marks threads `running` for > 10 min as `failed` and publishes an `error` event (`code: orphaned`). The patient can send a new message to continue. There is no admin resume endpoint yet |
| Orphaned threads (`awaiting_approval` for days) | Nobody reviewed it | Not automated yet (`approval_sla_watch` is planned): the queue shows the wait time; a clinician can reject with a note to close it. Never auto-approve |
| Same task executed twice | `visibility_timeout` shorter than the run | Keep `visibility_timeout` > `task_time_limit`; side-effect tools are idempotent |
| SSE stream silent | Proxy buffering | Disable buffering (`X-Accel-Buffering: no`, nginx `proxy_buffering off`), keep heartbeats |
| `GraphRecursionError` spikes | Prompt regression causing ping-pong | Check routing evals; roll back the prompt version |
| Fallback rate high / many 429s | Free-tier RPM/RPD exhausted | Lower worker concurrency; check daily quota in the Groq console / AI Studio; daily quotas reset, so wait or upgrade |
| Checkpoint table growing fast | No checkpoint purge yet (`purge_old_threads` is planned) | Delete finished threads with the checkpointer's `delete_thread`; `beat` already purges expired patient memory daily (`purge_patient_memory`) |
| Chroma returns nothing | Different embedding model at write vs query time | Re-ingest with the configured `GEMINI_EMBEDDING_MODEL` |
| `prepared statement already exists` | PgBouncer in transaction mode | Keep `prepare_threshold=0` in the pool kwargs |

## 9. Monitoring checklist
- Queue depth and task latency (Flower / Prometheus exporter)
- Approvals pending by priority, and oldest pending age
- LLM error, fallback, and token-spend rates per provider
- Guardrail blocks per day; red-flag escalations per day
- `/health` probe every 30 s
