FROM node:22-alpine

LABEL org.opencontainers.image.title="Reikun Web" \
      org.opencontainers.image.description="Reikun Web UI" \
      org.opencontainers.image.source="https://github.com/AnkS4/Reikun" \
      org.opencontainers.image.authors="Aniket Satbhai" \
      org.opencontainers.image.licenses="Apache-2.0"

WORKDIR /app

# Copy package files (context is the repo root in this build)
COPY web/package*.json ./

# Install dependencies. npm's optional-deps resolution can drop the
# platform-specific rolldown native binding on musl (npm/cli#4828), so install
# it explicitly at the version rolldown declares — for the build host's
# architecture (x64 or arm64), or npm refuses it with EBADPLATFORM.
# No "new npm version available" banner in build logs.
ENV NPM_CONFIG_UPDATE_NOTIFIER=false
RUN npm ci \
    && binding="@rolldown/binding-linux-$(node -p process.arch)-musl" \
    && npm install --no-save \
       "${binding}@$(node -p "require('rolldown/package.json').optionalDependencies['${binding}'] || require('rolldown/package.json').version")"

# Copy source, plus the shared data the SPA imports at build time.
# i18n/ and data/ sit at / so web's relative '../../../i18n/*.json' and
# '../../../data/...' imports resolve the same way in this image and in a local
# repo build (siblings of the web root).
COPY web/ ./
COPY LICENSE NOTICE /
COPY i18n/ /i18n/
# The server-side kanji prerender and the kana page import these.
COPY data/processed/ja/kanji_table.json data/processed/ja/strokes.json data/processed/ja/kana.json /data/processed/ja/

# PUBLIC_API_BASE and PUBLIC_AUDIO_BASE are baked into the static bundle
# ($app/env/public declares both `static: true`) — pass them as build args
# (docker-compose's web service does) or the empty values fall back to the
# defaults in src/env.ts.
ARG PUBLIC_API_BASE=""
ENV PUBLIC_API_BASE="${PUBLIC_API_BASE}"
ARG PUBLIC_AUDIO_BASE=""
ENV PUBLIC_AUDIO_BASE="${PUBLIC_AUDIO_BASE}"

# Build the app
RUN npm run build

# Expose dev port (5173) for local development with `docker compose run --rm web npm run dev`
EXPOSE 5173

# vite preview writes a temp config bundle under node_modules/.vite-temp, so
# the tree must be writable by the runtime user.
RUN chown -R node:node /app

# Run as the image's built-in unprivileged `node` user (uid 1000), matching the
# backend image's non-root `app` user.
USER node

CMD ["npm", "run", "preview", "--", "--host", "--port", "5173"]
