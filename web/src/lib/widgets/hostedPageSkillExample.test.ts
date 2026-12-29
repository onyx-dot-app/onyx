/**
 * @jest-environment jsdom
 */
import { readFileSync } from "node:fs";
import path from "node:path";
import {
  startPageBridge,
  type PostedDataRequest,
} from "@tests/setup/pageBridgeTestUtils";

// The hosted-page skill's examples of saved data and of a data request, on
// the frame's own bridge: the agent copies them, so they must work as the
// skill says.
const SKILL = path.join(
  __dirname,
  "../../../../backend/onyx/skills/builtin/hosted-page/SKILL.md"
);

let bridge: ReturnType<typeof startPageBridge>;

async function answer(request: PostedDataRequest, outcome: object) {
  bridge.deliver({ type: "data", id: request.id, ...outcome });
  for (let turn = 0; turn < 10; turn++) await Promise.resolve();
}

function addTask(text: string) {
  bridge.press();
  (document.getElementById("task-text") as HTMLInputElement).value = text;
  document.getElementById("task-add")!.click();
}

const tasks = () =>
  Array.from(
    document.querySelectorAll("#tasks li"),
    (item) => item.textContent
  );
const status = () => document.getElementById("tasks-status")!.textContent;

/** Runs the first HTML example of the skill's section `heading`. */
function runExample(heading: string) {
  const example = new RegExp(
    `## ${heading}[\\s\\S]*?\`\`\`html\\n([\\s\\S]*?)\`\`\``
  ).exec(readFileSync(SKILL, "utf8"))![1]!;
  const [markup, script] = example.split("<script>");
  document.body.innerHTML = markup!;
  bridge.sent();
  new Function(script!.replace("</script>", ""))();
}

const issues = () =>
  Array.from(
    document.querySelectorAll("#issues li"),
    (item) => item.textContent
  );
const issuesStatus = () =>
  document.getElementById("issues-status")!.textContent;

beforeAll(() => {
  bridge = startPageBridge("frame-secret");
});

test("the skill's data request example shows the result with its time", async () => {
  runExample("Data requests");
  expect(issuesStatus()).toBe("Loading the issues.");
  const [call] = bridge.sent();
  expect(call).toMatchObject({ type: "runRequest", name: "open_issues" });
  await answer(call!, {
    ok: true,
    result: {
      result: [{ title: "Fix the login" }, { title: "Add a chart" }],
      fetchedAt: "2026-12-29T18:00:00Z",
    },
  });
  expect(issues()).toEqual(["Fix the login", "Add a chart"]);
  expect(issuesStatus()).toBe(
    "As of " + new Date("2026-12-29T18:00:00Z").toLocaleString()
  );
});

test("the skill's data request example shows the error's own text", async () => {
  runExample("Data requests");
  const [call] = bridge.sent();
  await answer(call!, {
    ok: false,
    error: {
      code: "stopped",
      message: "This data is stopped.",
      cause: "policy",
    },
  });
  expect(issues()).toEqual([]);
  expect(issuesStatus()).toBe("This data is stopped.");
});

test("the skill's saved data example reads, saves, and saves again after a conflict", async () => {
  runExample("Saved data");

  // The page reads its list when it opens.
  expect(status()).toBe("Loading the tasks.");
  const [read] = bridge.sent();
  expect(read).toMatchObject({ type: "getData", name: "tasks" });
  await answer(read!, {
    ok: true,
    result: { value: ["Write the plan"], revision: 1, updatedAt: "2026-12-29" },
  });
  expect(tasks()).toEqual(["Write the plan"]);
  expect(status()).toBe("");

  // Someone else saved first: the page makes the change again on their list.
  addTask("Call Ada");
  const [stale] = bridge.sent();
  expect(stale).toMatchObject({
    type: "setData",
    json: '["Write the plan","Call Ada"]',
    revision: 1,
  });
  await answer(stale!, {
    ok: false,
    error: {
      code: "conflict",
      message: "The list changed.",
      current: { value: ["Write the plan", "Book a room"], revision: 2 },
    },
  });
  const [again] = bridge.sent();
  expect(again).toMatchObject({
    type: "setData",
    json: '["Write the plan","Book a room","Call Ada"]',
    revision: 2,
  });
  await answer(again!, { ok: true, result: { revision: 3 } });
  expect(tasks()).toEqual(["Write the plan", "Book a room", "Call Ada"]);

  // A person who cannot edit the page keeps the list and reads why.
  addTask("Order lunch");
  const [refused] = bridge.sent();
  expect(refused).toMatchObject({ type: "setData", revision: 3 });
  await answer(refused!, {
    ok: false,
    error: { code: "read_only", message: "You cannot change it." },
  });
  expect(tasks()).toEqual(["Write the plan", "Book a room", "Call Ada"]);
  expect(status()).toBe("You can read this list, but you cannot change it.");
});
