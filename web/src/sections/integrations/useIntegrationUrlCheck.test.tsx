import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { Button, Text } from "@opal/components";
import IntegrationUrlInput from "@/sections/integrations/IntegrationUrlInput";
import {
  useIntegrationUrlCheck,
  type UrlProbe,
  type UrlProbeOutcome,
} from "@/sections/integrations/useIntegrationUrlCheck";
import messages from "@/i18n/messages/en.json";

const add = messages.admin.integrations.add;
const LABEL = "Server URL";
const SAVED = "https://mcp.example.com/";
const OTHER = "https://other.example.com/";
const INVALID = "Enter a valid URL.";

interface HarnessProps {
  initialUrl: string | null;
  initialValue?: string;
  probe: UrlProbe<string>;
  onPassed: (url: string | null, result: string) => void | string;
}

function Harness(props: HarnessProps) {
  const urlCheck = useIntegrationUrlCheck({ ...props, invalidError: INVALID });
  return (
    <>
      <IntegrationUrlInput label={LABEL} {...urlCheck.inputProps} />
      <Button onClick={() => void urlCheck.check()}>Continue</Button>
      <Text>{`Checked: ${urlCheck.checkedUrl ?? "none"}`}</Text>
    </>
  );
}

/** A probe that answers when the test resolves it. */
function heldProbe() {
  const calls: {
    url: string | null;
    signal: AbortSignal;
    resolve: (outcome: UrlProbeOutcome<string>) => void;
  }[] = [];
  const probe = jest.fn<
    Promise<UrlProbeOutcome<string>>,
    [string | null, AbortSignal]
  >(
    (url, signal) =>
      new Promise((resolve) => calls.push({ url, signal, resolve }))
  );
  return { probe, calls };
}

function renderCheck(props: Partial<HarnessProps> = {}) {
  const held = heldProbe();
  const onPassed = jest.fn<void | string, [string | null, string]>();
  render(
    <Harness
      initialUrl={SAVED}
      probe={held.probe}
      onPassed={onPassed}
      {...props}
    />
  );
  return {
    ...held,
    onPassed,
    user: setupUser(),
    input: screen.getByRole("textbox", { name: LABEL }),
  };
}

function spinner() {
  return screen.queryByRole("status", { name: add.detecting });
}

test("the pencil enters edit mode with the caret at the end and nothing selected", async () => {
  const { user, input } = renderCheck();
  expect(input).toHaveAttribute("readonly");

  await user.click(screen.getByRole("button", { name: add.editUrl }));

  expect(input).not.toHaveAttribute("readonly");
  expect(input).toHaveFocus();
  expect((input as HTMLInputElement).selectionStart).toBe(SAVED.length);
  expect((input as HTMLInputElement).selectionEnd).toBe(SAVED.length);
});

test("a click on the read-only URL enters edit mode", async () => {
  const { user, input } = renderCheck();

  await user.click(input);

  expect(input).not.toHaveAttribute("readonly");
  expect((input as HTMLInputElement).selectionStart).toBe(SAVED.length);
  expect((input as HTMLInputElement).selectionEnd).toBe(SAVED.length);
});

test("the refresh icon shows only while the value differs from the checked URL", async () => {
  const { user, input } = renderCheck();
  await user.click(input);
  expect(screen.queryByRole("button", { name: add.checkAgain })).toBeNull();

  await user.type(input, "x");
  expect(screen.getByRole("button", { name: add.checkAgain })).toBeVisible();

  await user.type(input, "{Backspace}");
  expect(screen.queryByRole("button", { name: add.checkAgain })).toBeNull();
});

test("Enter checks the value, with a spinner in the field, and a pass calls onPassed", async () => {
  const { user, input, probe, calls, onPassed } = renderCheck();
  await user.click(input);
  await user.clear(input);
  await user.paste(OTHER);

  await user.keyboard("{Enter}");
  expect(probe).toHaveBeenCalledWith(OTHER, expect.any(AbortSignal));
  expect(spinner()).toBeVisible();
  expect(screen.queryByRole("button", { name: add.checkAgain })).toBeNull();

  calls[0]?.resolve({ result: "found" });
  expect(
    await screen.findByRole("button", { name: add.editUrl })
  ).toBeVisible();
  expect(onPassed).toHaveBeenCalledWith(OTHER, "found");
  expect(input).toHaveValue(OTHER);
  expect(screen.getByText(`Checked: ${OTHER}`)).toBeVisible();
});

test("blur checks a changed value, and a check runs on after the blur", async () => {
  const { user, input, probe, calls, onPassed } = renderCheck();
  await user.click(input);
  await user.type(input, "mcp");

  await user.tab();
  expect(probe).toHaveBeenCalledTimes(1);
  expect(calls[0]?.signal.aborted).toBe(false);
  expect(spinner()).toBeVisible();

  calls[0]?.resolve({ result: "found" });
  await waitFor(() =>
    expect(onPassed).toHaveBeenCalledWith(`${SAVED}mcp`, "found")
  );
  expect(calls[0]?.signal.aborted).toBe(false);
});

test("a failed check keeps the typed value and its error, then Escape returns to the checked URL", async () => {
  const { user, input, calls, onPassed } = renderCheck();
  await user.click(input);
  await user.clear(input);
  await user.paste(OTHER);
  await user.keyboard("{Enter}");

  calls[0]?.resolve({ error: "Onyx cannot reach it." });
  expect(await screen.findByText("Onyx cannot reach it.")).toBeVisible();
  expect(input).toHaveValue(OTHER);
  expect(input).not.toHaveAttribute("readonly");
  expect(onPassed).not.toHaveBeenCalled();

  await user.keyboard("{Escape}");
  expect(input).toHaveValue(SAVED);
  expect(input).toHaveAttribute("readonly");
  expect(screen.queryByText("Onyx cannot reach it.")).toBeNull();
});

test("blur after a failed check returns to the checked URL with no new check", async () => {
  const { user, input, probe, calls } = renderCheck();
  await user.click(input);
  await user.clear(input);
  await user.paste(OTHER);
  await user.keyboard("{Enter}");
  calls[0]?.resolve({ error: "Onyx cannot reach it." });
  await screen.findByText("Onyx cannot reach it.");

  await user.tab();

  expect(probe).toHaveBeenCalledTimes(1);
  expect(input).toHaveValue(SAVED);
  expect(input).toHaveAttribute("readonly");
});

test("onPassed can refuse the URL: the field stays in edit mode with its error", async () => {
  const { user, input, calls } = renderCheck({
    onPassed: () => "The save failed.",
  });
  await user.click(input);
  await user.clear(input);
  await user.paste(OTHER);
  await user.keyboard("{Enter}");

  calls[0]?.resolve({ result: "found" });
  expect(await screen.findByText("The save failed.")).toBeVisible();
  expect(input).toHaveValue(OTHER);
  expect(screen.getByText(`Checked: ${SAVED}`)).toBeVisible();
});

test("Escape, or blur with no change, leaves edit mode with no check", async () => {
  const { user, input, probe } = renderCheck();
  await user.click(input);
  await user.keyboard("{Escape}");
  expect(input).toHaveAttribute("readonly");

  await user.click(input);
  await user.type(input, "x{Backspace}");
  await user.tab();
  expect(input).toHaveAttribute("readonly");
  expect(probe).not.toHaveBeenCalled();
});

test("Escape drops the typed value", async () => {
  const { user, input, probe } = renderCheck();
  await user.click(input);
  await user.type(input, "mcp{Escape}");

  expect(input).toHaveValue(SAVED);
  expect(input).toHaveAttribute("readonly");
  expect(probe).not.toHaveBeenCalled();
});

test("a value that is no URL shows the error with no probe", async () => {
  const { user, input, probe } = renderCheck();
  await user.click(input);
  await user.clear(input);
  await user.paste("not a url");
  await user.keyboard("{Enter}");

  expect(screen.getByText(INVALID)).toBeVisible();
  expect(probe).not.toHaveBeenCalled();
});

test("with no checked URL, the field is editable, blur checks nothing, and a check can be started", async () => {
  const { user, input, probe, calls, onPassed } = renderCheck({
    initialUrl: null,
    initialValue: OTHER,
  });
  expect(input).not.toHaveAttribute("readonly");
  expect(screen.queryByRole("button", { name: add.editUrl })).toBeNull();
  await user.click(input);
  await user.tab();
  expect(probe).not.toHaveBeenCalled();

  await user.click(screen.getByRole("button", { name: "Continue" }));
  calls[0]?.resolve({ result: "found" });
  expect(
    await screen.findByRole("button", { name: add.editUrl })
  ).toBeVisible();
  expect(onPassed).toHaveBeenCalledWith(OTHER, "found");
});

test("a blank value probes with no URL", async () => {
  const { user, probe, calls, onPassed } = renderCheck({ initialUrl: null });

  await user.click(screen.getByRole("button", { name: "Continue" }));
  expect(probe).toHaveBeenCalledWith(null, expect.any(AbortSignal));
  calls[0]?.resolve({ result: "from a file" });
  await waitFor(() =>
    expect(onPassed).toHaveBeenCalledWith(null, "from a file")
  );
  expect(screen.getByText("Checked: none")).toBeVisible();
});

test("a second check does not start while one runs", async () => {
  const { user, input, probe } = renderCheck();
  await user.click(input);
  await user.type(input, "mcp{Enter}");
  await user.click(screen.getByRole("button", { name: "Continue" }));

  expect(probe).toHaveBeenCalledTimes(1);
});
