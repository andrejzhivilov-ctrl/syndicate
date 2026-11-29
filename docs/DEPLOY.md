# Розгортання Єви на сервері

Усе виконує Андрій на сервері (`ssh root@<сервер>`), по одній команді. Секрети на екран не виводяться.

## 1. Перенести секрети зі старої системи (поки вона ще працює)

```bash
umask 077; grep '^CLAUDE_CODE_OAUTH_TOKEN=' /etc/syndicate/claude-runner.env > /etc/syndicate/eva.env
```

```bash
cd /opt/syndicate && docker compose exec -T syndicate-agent python - >> /etc/syndicate/eva.env <<'PY'
import asyncio, os, sys
import structlog
structlog.configure(logger_factory=structlog.PrintLoggerFactory(sys.stderr))
from src.vault_client import VaultClient
async def main():
    vault = VaultClient(os.environ["VAULT_ADDR"], os.environ["VAULT_ROLE_ID"], os.environ["VAULT_SECRET_ID"])
    await vault.authenticate()
    try:
        bot = await vault.get_secret("secret/data/syndicate/telegram/eva")
        owner = await vault.get_secret("secret/data/syndicate/telegram")
        print("TELEGRAM_BOT_TOKEN=" + bot["bot_token"])
        print("TELEGRAM_OWNER_ID=" + str(owner["owner_user_id"]))
    finally:
        await vault.aclose()
asyncio.run(main())
PY
```

Перевірка (лише назви): `cut -d= -f1 /etc/syndicate/eva.env` → `CLAUDE_CODE_OAUTH_TOKEN`, `TELEGRAM_BOT_TOKEN`,
`TELEGRAM_OWNER_ID`.

## 2. GitHub-токен для Єви
github.com → Settings → Developer settings → Fine-grained tokens → Generate. Repository access: лише
`syndicate`. Permissions: Contents — Read and write, Pull requests — Read and write. Строк — 90 днів.
Додай у `/etc/syndicate/eva.env` одним рядком `GITHUB_TOKEN=...` (`nano`, Ctrl+O, Enter, Ctrl+X).

## 3. Резервна копія і зупинка старої системи

```bash
mkdir -p /root/backup-pre-eva && cd /opt/syndicate && cp .env /root/backup-pre-eva/old.env && cp /etc/syndicate/*.env /root/backup-pre-eva/
```

```bash
cd /opt/syndicate && docker compose -f deploy/docker-compose.claude.yml down; docker compose -f deploy/docker-compose.hermes.yml down; docker compose -f deploy/docker-compose.voice.yml down; docker compose down
```

```bash
tar czf /root/backup-pre-eva/data.tgz -C /data eva postgres redis garage sam fin kira marshal architect audit doc kodex voices
```

## 4. Видалити старе

Незворотно (дані лишаються в `/root/backup-pre-eva`):

```bash
docker volume rm deploy_claude_home deploy_sam_hermes_data deploy_trainer_hermes_data deploy_postgres_data deploy_redis_data syndicate_eva_data syndicate_postgres_data syndicate_redis_data syndicate_garage_data syndicate_garage_meta syndicate_embeddings_data syndicate_whisper_data whisper_turbo_cache; docker image prune -a -f
```

```bash
rm -rf /data/eva /data/postgres /data/redis /data/garage /data/embeddings /data/whisper /data/sam /data/fin /data/kira /data/marshal /data/architect /data/audit /data/doc /data/kodex /data/clamav /data/voices && rm -f /etc/syndicate/hermes-*.env /etc/syndicate/claude-runner.env
```

**Не видаляються:** `/data/obsidian_vault` (Second Brain), `/data/backups`, `/data/vault` і `/opt/eva` (старий
Vault зі старими API-ключами: знадобляться, коли Єві треба буде якийсь із них), `/data/nginx-certs`.

## 5. Новий код і запуск

```bash
cd /opt/syndicate && rm -f .env && git pull --ff-only && install -d -m 700 -o 1001 -g 1001 /etc/syndicate/eva-secrets
```

```bash
docker compose up -d --build && sleep 20 && docker compose logs --tail 20 eva
```

У журналі має бути `prepare: cloned`. Далі пиши Єві в Telegram.

## 6. Додатково (коли вирішиш)

**Google (Drive, Sheets, Docs).** console.cloud.google.com → новий проєкт → APIs: Drive, Sheets, Docs →
IAM → Service accounts → Create → Keys → Add key → JSON. Поділися потрібними теками й таблицями з поштою
сервісного акаунта (вигляду `...@...iam.gserviceaccount.com`). Файл на сервер з ПК:

```powershell
scp google-sa.json root@<сервер>:/etc/syndicate/eva-secrets/google-sa.json
```

```bash
chown 1001:1001 /etc/syndicate/eva-secrets/google-sa.json && chmod 600 /etc/syndicate/eva-secrets/google-sa.json
```

Сервісний акаунт бачить лише те, чим ти з ним поділився. Особистий Gmail і календар через нього не відкриваються.

**Сервер для Єви (root).** Дає Єві повний доступ до сервера командою `ssh server`. Небезпечні дії вона робить
лише після твого «так», але підкинута в чужому тексті інструкція в найгіршому разі = захоплення сервера.

```bash
install -d -m 700 -o 1001 -g 1001 /etc/syndicate/eva-secrets/ssh && ssh-keygen -q -t ed25519 -N "" -C eva -f /etc/syndicate/eva-secrets/ssh/id_ed25519 && cat /etc/syndicate/eva-secrets/ssh/id_ed25519.pub >> /root/.ssh/authorized_keys && chown -R 1001:1001 /etc/syndicate/eva-secrets/ssh && cd /opt/syndicate && docker compose restart eva
```

**Відкликати:** прибрати рядок `eva` з `/root/.ssh/authorized_keys`, видалити файл ключа чи JSON, перевипустити
GitHub-токен.
