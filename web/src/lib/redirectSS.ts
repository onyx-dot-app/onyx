import { NextRequest } from "next/server";

export const getDomain = (request: NextRequest) => {
  if (process.env.WEB_DOMAIN) {
    return process.env.WEB_DOMAIN;
  }

  return request.nextUrl.origin;
};
