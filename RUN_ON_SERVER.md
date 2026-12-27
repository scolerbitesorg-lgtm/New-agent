# ARO Linux Server par chalane ke 10 aasaan commands (Phone SSH Guide)

Bhai, ye 10 commands ek-ek karke apne Ubuntu/Debian Linux server par SSH se copy-paste karo. Phone se SSH karne par bhi bilkul simple hai.

## Command 1 — Zip server par upload karo aur unzip karo
```bash
unzip -o aro.zip -d ~/ && cd ~/aro
```

## Command 2 — Full server setup chalao (Python deps, Playwright Chromium, Xvfb, non-root user `aro`)
```bash
sudo bash scripts/server_setup.sh
```

## Command 3 — Apni API keys `.env` me daalo (chat me kabhi mat bhejo!)
```bash
sudo -u aro nano ~/aro/.env
```
(Save karne ke liye: `Ctrl+O` -> `Enter` -> `Ctrl+X`. `ARO_GATEWAY_TOKEN` zaroori hai — bina token gateway start hi nahi hoga. Token aise banao: `openssl rand -hex 24`. Saath me ek LLM key jaise `GEMINI_API_KEY` ya `GROQ_API_KEY` bhar do.)

## Command 4 — Optional: Rootless Docker (ya Podman) setup karo — `docker` group mat use karo!
> **Security warning:** `docker` group root-equivalent hota hai (host root access de deta hai), isliye `aro` user ko usme add mat karo.
```bash
sudo apt-get install -y uidmap dbus-user-session docker-ce-rootless-extras && sudo -iu aro dockerd-rootless-setuptool.sh install && sudo -iu aro docker pull python:3.12-slim node:22-slim alpine:3.20
```
*(Alternative: `sudo apt-get install -y podman` karke rootless Podman use karo.)*

## Command 5 — Docker sandbox isolation test chalao (check `/etc/shadow`, network none, read-only rootfs)
```bash
sudo -u aro bash -lc 'cd ~/aro && source .venv/bin/activate && python3 -m unittest tests/test_docker_sandbox.py -v'
```

## Command 6 — Poora live proof suite chalao (7 checks: tests, catalog, benchmark, native vs json, 4 browsers, kill -9, real 429)
```bash
sudo -u aro bash -lc 'cd ~/aro && source .venv/bin/activate && ./scripts/prove_all.sh'
```

## Command 7 — Proof summary aur screenshots list dekho
```bash
ls -lt proof/ && cat proof/$(ls -1t proof/ | head -1)/SUMMARY.md
```

## Command 8 — Gateway background me start karo (`systemd` service install)
```bash
sudo cp systemd/aro.service /etc/systemd/system/aro.service && sudo systemctl daemon-reload && sudo systemctl enable --now aro
```

## Command 9 — Health check aur logs dekho
```bash
curl -s http://127.0.0.1:18789/api/health && echo "" && sudo journalctl -u aro -n 20 --no-pager
```

## Command 10 — Alternative: Docker Compose se chalana ho to (non-root + read-only rootfs + `no-new-privileges`)
```bash
docker compose up -d --build && docker compose ps
```
> **Note:** Docker Compose mode hamesha `code_run` ko `local` mode (`ARO_CODE_SANDBOX=local`) me chalata hai — `docker.sock` mount nahi kiya jata kyunki wo host root-equivalent hai.
