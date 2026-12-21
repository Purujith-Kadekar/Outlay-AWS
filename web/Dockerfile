# The React app, built with Node and served by nginx.
FROM node:22-slim AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci --silent
COPY vite.config.js ./
COPY client ./client
RUN npm run build

FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY web/nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
