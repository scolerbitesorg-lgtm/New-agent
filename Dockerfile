FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

RUN apt-get update && apt-get install -y --no-install-recommends \
    nodejs npm git curl ffmpeg ca-certificates xvfb \
  && npm install -g pnpm \
  && rm -rf /var/lib/apt/lists/* \
  && groupadd --gid 10001 aro \
  && useradd --uid 10001 --gid aro --create-home --shell /bin/bash aro

WORKDIR /opt/aro
COPY . /opt/aro

RUN pip install --no-cache-dir -r /opt/aro/core/requirements.txt \
  && cd /opt/aro/gateway && (pnpm install --frozen-lockfile || pnpm install) \
  && mkdir -p /agent/skills /agent/skills_vault /agent/memory /agent/tasks /agent/vault /agent/logs /agent/code /agent/profiles /agent/artifacts /home/aro/.config/aro \
  && chown -R aro:aro /agent /home/aro /opt/aro \
  && chmod +x /opt/aro/aro

ENV ARO_HOME=/agent
ENV ARO_HOST=127.0.0.1
ENV ARO_PORT=18789
ENV HOME=/home/aro

USER 10001:10001

EXPOSE 18789
VOLUME ["/agent"]

CMD ["/opt/aro/aro", "start"]
