# AgroPilot

AgroPilot helps a grower manage agricultural crops with modern AI. 


## Where to start

Services live under `services/`. The service in the repository today is `registry-service`, a FastAPI application. 

```bash
cd services/registry-service
uv sync
uv run uvicorn main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000/health. A running service returns `{"status": "ok"}`.

## Deploy

CI deploys `main` to one EC2 instance after every check has passed (the `deploy` job in `.github/workflows/ci.yaml`). The script is `deploy/deploy.sh`, and it runs from the commit being deployed.

```text
EC2 (Elastic IP)
  frontend            :3000   0.0.0.0 (open to the internet)
  planner-service     :8002   127.0.0.1
  weather-service     :8001   127.0.0.1
  registry-service    :8000   127.0.0.1
  postgres 16         :5432   127.0.0.1 (Docker, volume agropilot-pgdata)
```

- **Layout.** Code is in `/opt/agropilot/releases/<commit>`, and `/opt/agropilot/current` points at the live one. Settings are in `/opt/agropilot/shared/<service>.env`, written from scratch on every run. The services run as user `agropilot` under systemd (`agropilot-*.service`).
- **Secrets.** Repository secrets: `EC2_HOST`, `EC2_SSH_KEY`. Environment `production`: `PG_OWNER_PASSWORD` and `PG_APP_PASSWORD`, using only letters, digits and `. _ ~ -`.
- **Repository variables.** `AWS_S3_BUCKET` (the photo bucket name), `AWS_REGION` (its region, for example `us-east-1`) and `AWS_S3_BUCKET_OWNER` (the bucket owner's 12-digit account id). They are not secrets: the instance role gives the access. The deploy stops at once and names any that is missing.
- **Security group.** Open: 22 (SSH) and 3000 (frontend). Closed: 8000, 8001, 8002 and 5432.
- **Roll back.** Re-run the deploy job of an older green run. That commit's script and code go back to the instance, and `main` stays where it is. There is no automatic rollback.
- **Logs.** Every step prints `installing X` or `X already present`. The first run installs Docker, uv, Node and PostgreSQL, and prints `first deploy, nothing to back up`. A later run changes only what differs.
- **Database.** Before the migrations, `registry` is backed up to `/opt/agropilot/backups` (the newest 7 are kept). Migrations are additive only. Never delete the `agropilot-pgdata` volume.
- **Health.** Each service must answer `/health` (frontend: `/`) within 60 seconds, or the job fails and stays red.

## Backlog

Feature ideas outside the task spec. Per the instructor's rule, every such idea goes here, not into the code.

- **Observer/notifications.** Notify the grower when a new forecast changes the plan (not needed now: everything is request/response).
- **Grower override of the daily recommendation.** The grower can change today's run time (for example, after a local rain the forecast missed). The override is stored and shown next to the calculated value, so the engine's numbers stay untouched and auditable. Needs: an overrides table, an endpoint in planner-service, and an edit control on the plot page.
- Add numeric constraints (ge/gt) to the Plot response model, matching PlotArea and the registry rule (docs/Swagger only — input is already validated by FR-1.3).
- Planner API: return morning depletion so the gauge can show before/after watering.
- **Daily irrigation mode (grower's choice).** Today the planner waits until 30% of the soil water is used, then refills it in one long run (for example in November: one 7 h run, then about a week with no water). Many drip growers prefer "daily replacement": every day, give back what the crop used, so runs are short and the soil stays near full. Both follow FAO-56. Needs: a per-plot setting and a second scheduling rule in the planner engine; the water balance stays the same.
- **Upload a plot photo from the frontend.** The registry API has `POST /v1/plots/{id}/photo` and `GET /v1/plots/{id}/photo`; the frontend has no upload control yet.
- **Delete the S3 object when its plot is deleted.** Deleting a plot leaves its photo object in S3 (the DB row is removed). Options: delete the object on plot delete, or an S3 lifecycle rule.
- **Re-encode uploaded images** to strip anything malicious. The magic-byte check proves the file type, not that the file is clean.
- **Migration tracking (Alembic or a `schema_migrations` table).** `migrations/*.sql` are idempotent and run by hand or by the setup and seed commands; nothing records which ones ran.
- **Mutation testing (mutmut).** 100% coverage means every line ran, not that it is right. mutmut changes the code (for example `<` to `<=`) and checks that a test fails for each change.
- **SonarCloud CI-based analysis (scanner in ci.yaml).** PR-level config and real coverage in SonarCloud: automatic analysis does not import coverage.
- **Back up to S3.** The `pg_dump` files stay on the instance's disk today.
- **systemd `LoadCredential=`** instead of the env files with secrets in `/opt/agropilot/shared`.
- **One Unix user per service.** Today the four services share `agropilot`.
- **Pin the EC2 host key** with the `fingerprint` input of `appleboy/ssh-action`. Today the SSH host key is not checked.