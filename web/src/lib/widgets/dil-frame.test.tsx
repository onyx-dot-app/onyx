/**
 * @jest-environment jsdom
 */
import { act, fireEvent, screen } from "@testing-library/react";
import type { WidgetTheme } from "@onyx-ai/shared/widgets";
import { drawDiagram } from "@/lib/widgets/dil-frame";

const callbacks: Array<(theme: WidgetTheme) => void> = [];
const failed = jest.fn();
const host = { save: jest.fn(), saveCsv: jest.fn() };
beforeEach(() => {
  jest.clearAllMocks();
  callbacks.length = 0;
  document.body.innerHTML = "";
  Object.assign(window, {
    onyx: {
      theme: { mode: "dark", variables: {}, reducedMotion: false },
      onThemeChange: (callback: (theme: WidgetTheme) => void) =>
        callbacks.push(callback),
    },
  });
});
const draw = (card: string, given = {}) =>
  act(async () => drawDiagram(card, failed, { ...host, ...given }));

test("draws a card in the frame's body and follows the chat's theme", async () => {
  await draw(
    '<card title="Seats"><metric label="Total" value={40 * 18} unit="usd"/></card>'
  );
  expect(screen.getByText("Seats")).toBeTruthy();
  expect(screen.getByText("$720")).toBeTruthy();
  expect(document.documentElement.classList.contains("dark")).toBe(true);
  act(() =>
    callbacks[0]!({ mode: "light", variables: {}, reducedMotion: false })
  );
  expect(document.documentElement.classList.contains("dark")).toBe(false);
  expect(failed).not.toHaveBeenCalled();
});

test("starts from the values of an earlier frame and gives each change to the app", async () => {
  await draw(
    `<card title="T">{@body const [n,setN]=DIL.useState(1)}<text>{n} seats</text><button label="Add" onClick={()=>setN(n+1)}/></card>`,
    { state: '[["n",4]]' }
  );
  expect(screen.getByText("4 seats")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add" }));
  expect(host.save).toHaveBeenLastCalledWith('[["n",5]]');
});

test("checks dollar amounts against the question and gives chart data to the app", async () => {
  const card = `<card title="T"><chart labels={["A","B"]} unit="usd"><series data={[4,8]}/></chart></card>`;
  await draw(card, { question: "Revenue was $4k and $8k" });
  expect(screen.getByRole("alert")).toBeTruthy();
  document.body.innerHTML = "";
  await draw(card);
  fireEvent.click(screen.getByRole("button", { name: "Download CSV" }));
  expect(host.saveCsv).toHaveBeenCalledWith(
    "chart.csv",
    expect.stringContaining("(usd)")
  );
  expect(failed).not.toHaveBeenCalled();
});

test("reports a card that cannot show", async () => {
  await draw('<card title="T"><metric label="A" value={missing}/></card>');
  expect(failed).toHaveBeenCalledTimes(1);
});
