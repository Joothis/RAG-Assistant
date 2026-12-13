# Build the static app with Node, serve it with unprivileged nginx (also proxies /api to the API).

FROM node:24.24.0-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
# Optional local-demo convenience: prefills the login password. It ends up in public JS, so it
# is empty unless explicitly passed (compose: WEB_DEMO_PASSWORD). Never use a real password.
ARG VITE_DEMO_PASSWORD=""
ENV VITE_DEMO_PASSWORD=${VITE_DEMO_PASSWORD}
RUN npm run build

FROM nginx:1.31.0-alpine
COPY nginx.conf security-headers.conf /etc/nginx/
COPY --from=build /app/dist /usr/share/nginx/html
# The config keeps the pid file and all temp paths under /tmp, so nginx runs as the
# unprivileged "nginx" user (uid 101) and the root filesystem can be read-only.
USER nginx
EXPOSE 8080
ENTRYPOINT ["nginx", "-g", "daemon off;"]
