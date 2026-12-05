# Installing Task Factory for production

**Status:** as built in slice P17 (29 November 2026). Tried end to end on one machine with a stand-in for the sandbox host. Not yet tried on two real machines, with a certificate from a public authority, or behind a real firewall: see "What has and has not been tried" at the end.

This is for whoever runs the server. For a development machine, `docker compose up` and the README are enough.

## What you are installing

Two machines.

```
            internet
               │ 443
        ┌──────▼───────┐
        │    proxy     │  HTTPS, certificates
        └──────┬───────┘
  application  │                          sandbox host
  host         ▼                          (nothing but Docker)
     frontend ─► api ─► postgres
                  │      redis             ┌────────────────┐
              worker ─────── TLS, both ───►│ Docker daemon  │
              beat          sides proven   │ test images    │
              backup                       │ test containers│
                                           └────────────────┘
```

- **The application host** holds the database, the encryption keys and the model keys. Only its ports 80 and 443 are open to the world.
- **The sandbox host** runs a Docker daemon and nothing else. The product builds repositories and runs their tests there, including code a model wrote. It is given no database address, no key and no credential.

**Why two.** A test run is held in a container with no network, but a container is not a perfect wall. If code under test gets out of one, it has the machine the container ran on. On the sandbox host that is: the repositories being tested at that moment, the images built for them, and the power to make later test results there untrustworthy. It is not the database, the keys or anyone's session. If you ever suspect the sandbox host, rebuild it; nothing on it needs keeping.

**One machine is a development installation.** The product does not start as production with the worker on a local Docker socket, and no setting changes that.

## What you need

| | Application host | Sandbox host |
|---|---|---|
| Docker with Compose | Yes | Docker only |
| A name in DNS pointing at it | Yes, the name people will use | A name or address the application host reaches it by |
| Open to the internet | 80 and 443 | Nothing inbound. Outbound to package indexes, for image builds |
| Open to the other host | | 2376, from the application host only |
| Size | 2 cores, 4 GB to start | What tests need: at least `SANDBOX_MAX_CPUS` cores and `SANDBOX_MAX_MEMORY_GB` GB for each job the worker runs at once |

## 1. The sandbox host

On any machine with `openssl`, make the certificates. The name is the one the application host will use to reach the sandbox host:

```
deploy/sandbox/make-certs.sh sandbox.internal.example.com ./sandbox-certs
```

- `sandbox-certs/server/` goes to the sandbox host.
- `sandbox-certs/client/` goes to the application host.
- `sandbox-certs/ca-key.pem` goes somewhere offline. Whoever holds it can make a certificate the sandbox will accept.

On the sandbox host, as root:

1. Copy `server/` to `/etc/docker/task-factory/`.
2. Put `deploy/sandbox/daemon.json` at `/etc/docker/daemon.json`. It makes the daemon listen on 2376 and accept only clients with a certificate from your authority.
3. If Docker was installed from a package that starts it with `-H fd://`, remove that flag from the service, or the daemon will refuse to start with two sets of hosts. On systemd: `systemctl edit docker`, then

   ```
   [Service]
   ExecStart=
   ExecStart=/usr/bin/dockerd
   ```
4. `systemctl restart docker`.
5. In the firewall, allow port 2376 from the application host's address only.

Check from the application host, with the client folder:

```
DOCKER_HOST=tcp://sandbox.internal.example.com:2376 DOCKER_TLS_VERIFY=1 \
  DOCKER_CERT_PATH=./sandbox-certs/client docker version
```

It must answer. Without `DOCKER_TLS_VERIFY` and the certificates it must not.

## 2. The application host

Check out the version you are installing, by its tag, and write `.env` beside `docker-compose.prod.yml`. `.env.example` describes every setting. The ones production needs:

| Setting | What |
|---|---|
| `APP_DOMAIN` | The name people use, for example `tasks.example.com`. The proxy gets a certificate for it |
| `POSTGRES_PASSWORD`, `REDIS_PASSWORD` | Long random values |
| `ENCRYPTION_KEYS` | From `docker compose -f docker-compose.prod.yml run --rm --no-deps api task-factory-admin generate-key`. **Keep a copy somewhere else.** It is not in the backups |
| `SANDBOX_HOST` | The name the certificates were made for |
| `SANDBOX_CERTS_DIR` | The `client/` folder. On Linux, `chown -R 10001 client/`: the worker runs as that user |
| `BACKUP_FOLDER` | A folder on this machine for the daily backups |
| `SANDBOX_MAX_MEMORY_GB`, `SANDBOX_MAX_CPUS`, `SANDBOX_MAX_MINUTES` | The most a workspace may ask for. Set them to what the sandbox host has |
| `WORKER_CONCURRENCY` | Jobs at once (default 2). Each may run a container up to the ceilings |
| Model settings | `REASONING_*`, `NON_REASONING_*`, `OPENAI_COMPATIBLE_HOSTS`, as in `.env.example` |
| Mail | `SMTP_HOST`, `MAIL_FROM` and the rest, optional. `SMTP_SECURITY=none` is refused in production |

`chmod 600 .env`. It holds every secret the product has.

Start it:

```
docker compose -f docker-compose.prod.yml up -d --build --wait
```

If the API or the worker does not start, its log says which setting it refused:

```
docker compose -f docker-compose.prod.yml logs api worker | grep "cannot start"
```

Make the first owner:

```
docker compose -f docker-compose.prod.yml exec api \
  task-factory-admin create-owner --email you@example.com --workspace "Name"
```

## 3. Check the installation

```
docker compose -f docker-compose.prod.yml exec api task-factory-admin check-deployment
```

One line for each thing the installation depends on:

| Line | Asks |
|---|---|
| started as production | `DEPLOYMENT=production`, and its settings were accepted |
| database | Reachable, and at this version's newest migration |
| redis | Reachable |
| worker | At least one answers |
| scheduler | Its task ran in the last two minutes |
| sandbox is a separate host | The worker reaches another machine, over a verified connection, by copy |
| sandbox answers | The Docker daemon answered the worker |
| limits fit the sandbox | The ceilings are not above what the sandbox host has |
| a test container has no network | A container started as a test is started could not reach out |
| mail | Set up, or not (a note, not a failure) |
| backup | The newest backup is less than 26 hours old |

It exits with an error if anything required failed. The first run fetches a small image on the sandbox host, so it can take a minute. `backup` fails until the first backup has been written, a few seconds after the stack first starts.

## Backups

- **What:** the whole database, once a day, as `task-factory-<time>.dump` in `BACKUP_FOLDER`. The newest `BACKUP_KEEP_DAYS` days are kept (default 14). The database is the only thing that holds what cannot be made again.
- **They do not leave the machine by themselves.** Copy `BACKUP_FOLDER` somewhere else, with whatever you already use. A backup on the disk that failed is no backup.
- **`ENCRYPTION_KEYS` are not in them,** on purpose: a backup holding them would be every stored credential in the clear. Keep the keys apart from the backups. A database restored without its keys keeps its tasks; its stored credentials and saved model keys cannot be opened and must be entered again.
- **A backup that fails** is logged by the `backup` service and tried again in fifteen minutes. `check-deployment` fails once the newest is more than 26 hours old. Nothing in the application tells an owner.

### Restoring

```
deploy/restore.sh /path/to/task-factory-20261129-020000.dump
```

It stops everything that writes, replaces the database with the backup, and starts the product, which runs any migrations the backup is behind on. It asks first: it replaces everything.

## Upgrading

1. Take a backup now: `docker compose -f docker-compose.prod.yml restart backup`, and wait for the new file.
2. Check out the new version's tag.
3. `docker compose -f docker-compose.prod.yml up -d --build --wait`. The API runs the migrations as it starts; workers wait for it.
4. `curl https://<name>/api/v1/health` shows the `version` and the `migration` now running. Then run `check-deployment`.

**Going back** is restoring the backup from step 1 with the earlier version checked out. Do not run migrations backwards on real data: the downward migrations exist and have not been tested on rows.

## Keeping it running

- **The sandbox's disk.** Every hour the worker removes, on the sandbox host, test images the product built more than `SANDBOX_IMAGE_DAYS` ago (default 14), containers it started that have stopped, and containers it started more than two hours ago. Only what carries the product's label. An image still wanted is built again when next needed.
- **Logs** are the containers' own, kept to 50 MB each: `docker compose -f docker-compose.prod.yml logs <service>`.
- **Certificates between the hosts** last 825 days. Run `make-certs.sh` again before then, into a new folder, and replace both sides.
- **A new encryption key:** add it to `ENCRYPTION_KEYS` with the next number, restart, and run `task-factory-admin reencrypt-credentials`.

## If you bring your own proxy

Leave the `proxy` service out and publish nothing else. Your proxy must do three things, or the product is not safe behind it:

1. Serve HTTPS only, and redirect plain HTTP.
2. **Replace** `X-Forwarded-For` with the address it saw. The sign-in attempt limit counts by that address; if a client can choose it, the limit does nothing.
3. Send everything to `frontend:3000`, and reach nothing else.

`APP_ORIGIN` must be the `https` address people use.

## What has and has not been tried

Tried, on 29 November 2026, on one machine, with a second Docker daemon standing in for the sandbox host (reached only over TLS with these certificates, sharing no folder with the worker):

- The stack started as production; only the proxy was published; the worker held no Docker socket.
- HTTPS, the redirect from plain HTTP, the headers, and a forged client address that did not reach the API.
- A real repository checked, with its test containers on the sandbox daemon and none on the application machine's.
- `check-deployment` passing, and failing with the sandbox stopped.
- A backup, and a restore that brought back what was there and not what was added after.
- With real models: a task generated and accepted, an edit of it validated, an evaluation of it completed, its package downloaded before and after a restore, and that package validated independently with the command line.

The detail is under "As built" for P17 in `docs/PLATFORM_SLICES.md`.

Not tried:

- Two real machines, and a firewall between them.
- A certificate from a public authority for a real name. The proxy was tried with `localhost`, for which it makes its own certificate.
- The systemd steps for the sandbox host's daemon: they are Docker's documented ones, written here from that documentation and not run.
- A restore onto a different machine.
