import { useState } from "react";
import { render, screen, setupUser } from "@tests/setup/test-utils";
import type { BundleEditorFile } from "@/lib/skills/bundleUpload";
import PluginFileEditor from "@/sections/plugins/PluginFileEditor";

const MANIFEST = ".claude-plugin/plugin.json";

function files(): BundleEditorFile[] {
  return [
    { path: MANIFEST, text: '{"name": "kit", "version": "1.0.0"}' },
    { path: "skills/review/SKILL.md", text: "Review." },
  ];
}

let latest: BundleEditorFile[] = [];

interface EditorProps {
  initial?: BundleEditorFile[];
  lockName?: boolean;
}

function Editor({ initial = files(), lockName }: EditorProps) {
  const [value, setValue] = useState(initial);
  latest = value;
  return (
    <PluginFileEditor
      files={value}
      onChange={setValue}
      disabled={false}
      lockName={lockName}
    />
  );
}

function manifestOf(list: BundleEditorFile[]): unknown {
  const file = list.find((item) => item.path === MANIFEST);
  return file && "text" in file ? JSON.parse(file.text) : null;
}

test("the name and description fields write plugin.json and keep its other fields", async () => {
  render(<Editor />);
  const user = setupUser();

  await user.type(
    screen.getByRole("textbox", { name: "Description" }),
    "Reviews code."
  );
  const name = screen.getByRole("textbox", { name: "Plugin Name" });
  await user.clear(name);
  await user.type(name, "review-kit");

  expect(manifestOf(latest)).toEqual({
    name: "review-kit",
    version: "1.0.0",
    description: "Reviews code.",
  });
});

test("a new version cannot change the name of its plugin", () => {
  render(<Editor lockName />);

  expect(screen.getByRole("textbox", { name: "Plugin Name" })).toBeDisabled();
  expect(screen.getByRole("textbox", { name: "Description" })).toBeEnabled();
});

test("a plugin.json that is not a JSON object turns the fields off and says why", () => {
  render(<Editor initial={[{ path: MANIFEST, text: "{" }]} />);

  expect(screen.getByRole("textbox", { name: "Plugin Name" })).toBeDisabled();
  expect(
    screen.getByText(/^plugin\.json is not a JSON object\./)
  ).toBeVisible();
});

test("files with no plugin.json say that the plugin needs one", () => {
  render(<Editor initial={[{ path: "skills/a/SKILL.md", text: "" }]} />);

  expect(
    screen.getByText(/^The plugin needs a plugin\.json file/)
  ).toBeVisible();
  expect(
    screen.queryByRole("textbox", { name: "Plugin Name" })
  ).not.toBeInTheDocument();
});

test("Add file adds a path once, in order, and opens it", async () => {
  render(<Editor />);
  const user = setupUser();
  const path = screen.getByRole("textbox", { name: "File path" });
  const add = async (value: string) => {
    await user.clear(path);
    await user.type(path, value);
    await user.click(screen.getByRole("button", { name: "Add file" }));
  };

  await add("commands/hello.md");
  expect(latest.map((file) => file.path)).toEqual([
    MANIFEST,
    "commands/hello.md",
    "skills/review/SKILL.md",
  ]);
  await user.type(
    screen.getByRole("textbox", { name: "Text of commands/hello.md" }),
    "Say hello."
  );
  expect(latest[1]).toEqual({ path: "commands/hello.md", text: "Say hello." });

  await add("commands/hello.md");
  expect(screen.getByRole("alert")).toHaveTextContent(
    "A file with this path already exists."
  );
  await add("../secrets.md");
  expect(screen.getByRole("alert")).toHaveTextContent(/^Type a path such as/);
  await add("./notes.md");
  expect(screen.getByRole("alert")).toHaveTextContent(/^Type a path such as/);
  // Onyx writes this folder on each read, so a file there would be lost.
  await add("onyx-commands/command-x/SKILL.md");
  expect(screen.getByRole("alert")).toHaveTextContent(
    /^Onyx writes the onyx-commands folder itself\./
  );
  expect(latest).toHaveLength(3);
});

test("the selected file can be removed, and a file that is not text shows a note", async () => {
  render(
    <Editor
      initial={[...files(), { path: "assets/logo.png", data: new Blob(["x"]) }]}
    />
  );
  const user = setupUser();

  await user.click(screen.getByRole("button", { name: "assets/logo.png" }));
  expect(screen.getByText(/^This file is not text/)).toBeVisible();

  await user.click(
    screen.getByRole("button", { name: "Remove assets/logo.png" })
  );
  expect(latest.map((file) => file.path)).toEqual([
    MANIFEST,
    "skills/review/SKILL.md",
  ]);
});
