import { readFileSync, readdirSync } from "fs";
import { join } from "path";

// A fixed id is shared by every copy of an icon on the page. The browser
// uses the first copy, so an icon is clipped away when that copy is hidden.
test("no icon references an element by a fixed id", () => {
  const offenders = readdirSync(__dirname)
    .filter((file) => file.endsWith(".tsx") && !file.includes(".test."))
    .filter((file) =>
      /url\(#/.test(readFileSync(join(__dirname, file), "utf8"))
    );
  expect(offenders).toEqual([]);
});
