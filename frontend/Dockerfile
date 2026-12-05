# The frontend image: a self-contained Next.js server.
#
# Built in two stages so the final image holds only what is needed to run:
# no package manager, no source, no development dependencies.

FROM node:24-alpine AS build
WORKDIR /app

# pnpm at the version in package.json's "packageManager" field.
RUN corepack enable

# Dependencies in their own layer, rebuilt only when the lock file changes.
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

COPY . .
# The build downloads the Inter font files so they can be served from this
# application instead of from a third party at run time.
RUN pnpm build

FROM node:24-alpine
WORKDIR /app

ENV NODE_ENV=production \
    PORT=3000 \
    HOSTNAME=0.0.0.0

# The standalone server, plus the two folders it does not copy by itself.
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
COPY --from=build /app/public ./public

# The image's built-in unprivileged user.
USER node

EXPOSE 3000

# API_URL is read when a request arrives, so it is set where the container
# runs (docker-compose.yml), not here.
CMD ["node", "server.js"]
