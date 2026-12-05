FROM node:24-bookworm-slim

WORKDIR /uptake/frontend

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
CMD ["npm", "run", "dev", "--", "--hostname", "0.0.0.0"]
