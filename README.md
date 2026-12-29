# AgroPilot - smart irrigation planning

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

CI deploys `main` to one EC2 instance after every check has passed and the four images are pushed (the `deploy` job in `.github/workflows/ci.yaml`). The stack runs with Docker Compose from the Docker Hub images tagged with the commit. The script is `deploy/deploy.sh`, and it is read from the commit being deployed.

```text
EC2 (Elastic IP), Compose project "agropilot" in /opt/agropilot/stack
  frontend            :3000   0.0.0.0 (open to the internet)
  planner-service     :8002   127.0.0.1
  weather-service     :8001   127.0.0.1
  registry-service    :8000   127.0.0.1
  postgres 17         (no port published; volume agropilot-pgdata17)
```

- **Layout.** `/opt/agropilot/stack` holds `compose.yaml` and `deploy/postgres/init-roles.sh`, downloaded from the public repo at the commit, plus the `.env` files (root only): the root `.env` (database passwords, image tag) and `services/<service>/.env` (S3 settings, Open-Meteo URL). No code is checked out on the instance.
- **Secrets.** Repository secrets: `EC2_HOST`, `EC2_SSH_KEY`. Environment `production`: `PG_OWNER_PASSWORD` and `PG_APP_PASSWORD`, using only letters, digits and `. _ ~ -`.
- **Repository variables.** `AWS_S3_BUCKET` (the photo bucket name), `AWS_REGION` (its region, for example `us-east-1`) and `AWS_S3_BUCKET_OWNER` (the bucket owner's 12-digit account id). They are not secrets: the instance role gives the access. The deploy stops at once and names any that is missing.
- **Security group.** Open: 22 (SSH) and 3000 (frontend). Closed: 8000, 8001 and 8002 (published on 127.0.0.1 only; the database publishes no port).
- **Roll back.** Re-run the deploy job of an older green run. That commit's script and images go back to the instance, and `main` stays where it is. There is no automatic rollback. The database only moves forward: migrations are additive, so an older image must run on the newer schema.
- **Passwords.** The database roles get their passwords once, when the volume `agropilot-pgdata17` is created. A later change of `PG_OWNER_PASSWORD` or `PG_APP_PASSWORD` does not change the roles, so the deploy fails at its health check. Change the role's password with `ALTER ROLE` in the `db` container first, then update the secret.
- **Logs.** Every step prints `installing X` or `X already present`. The first run installs the Docker compose plugin and creates the database, and prints `first deploy, nothing to back up`. A later run changes only what differs.
- **Database.** Before the migrations, `registry` is backed up to `/opt/agropilot/backups` (the newest 7 are kept). Migrations are additive only. Never delete the volumes `agropilot-pgdata17` or `agropilot-pgdata` (the old PostgreSQL 16 volume).
- **Health.** Each service must pass its Docker `HEALTHCHECK` within 180 seconds (`docker compose up --wait`), or the job fails and stays red.
- **One-time move from the old setup.** The first deploy after the switch stops the old systemd services (`agropilot-*` and `registry`), dumps the old PostgreSQL 16 database to `/opt/agropilot/backups/pre-compose-pg16-*.dump` (never pruned), and removes that container. The old volume and the old files on disk are kept. The new database starts empty and seeded, so the old data exists only in that dump. Restoring it is a separate decision, not part of the deploy.
- **Public repo and images.** The instance pulls the images from Docker Hub and downloads the two files from GitHub without a login. If either becomes private, `deploy/deploy.sh` must change. For a private Docker Hub repo, run `sudo docker login -u maorrcohen` once on the instance with a read-only Docker Hub token.
- **One-time manual step (not in the deploy).** The registry reaches S3 with the instance role, and containers need hop limit 2 to reach the instance metadata service. Set it once from a machine with AWS CLI access:

  ```bash
  aws ec2 modify-instance-metadata-options --instance-id <instance-id> --http-put-response-hop-limit 2
  ```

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
- **Secrets out of `.env` files.** Today the root `.env` and the `services/*/.env` files on the instance hold secrets (root only, in `/opt/agropilot/stack`). Docker secrets would keep them off the disk.
- **One user per container.** Today all four containers run as the same non-root user (uid 10001).
- **Pin the EC2 host key** with the `fingerprint` input of `appleboy/ssh-action`. Today the SSH host key is not checked.