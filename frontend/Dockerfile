# ---- build the SPA ------------------------------------------------------------
FROM node:22-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

# ---- serve with nginx (also reverse-proxies /api to the backend) ----------------
FROM nginx:1.27-alpine
RUN rm -f /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist /usr/share/nginx/html
# nginx config is mounted from ./nginx by docker-compose so TLS/certs can change without rebuilds
EXPOSE 80 443
