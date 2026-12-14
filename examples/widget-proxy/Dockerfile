FROM node:22-alpine

WORKDIR /app
COPY package.json ./
COPY src ./src
COPY examples ./examples

ENV PORT=8787
EXPOSE 8787
USER node
CMD ["node", "src/main.ts"]
