import { NextRequest } from "next/server";
import { proxy } from "@/proxy";
import { WIDGET_LIBRARY_PATH } from "@onyx-ai/shared/widgets";

// A visual's frame has an opaque origin, so its library requests carry no
// session cookie.
test("the proxy serves the visuals' libraries without a session", async () => {
  const response = await proxy(
    new NextRequest(`https://onyx.example.com${WIDGET_LIBRARY_PATH}chart.js`)
  );
  expect(response.status).toBe(200);
  expect(response.headers.get("location")).toBeNull();
  expect(response.headers.get("x-middleware-next")).toBe("1");
});
