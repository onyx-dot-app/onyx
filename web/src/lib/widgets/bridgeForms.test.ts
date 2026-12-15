/**
 * @jest-environment jsdom
 */
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

const posted = jest.fn();
// The bridge's listener for a user's press, which a test calls as a trusted
// event: a test cannot dispatch one.
let press: (event: { isTrusted: boolean }) => void = () => {};

beforeAll(() => {
  jest.spyOn(window, "postMessage").mockImplementation(posted);
  const listen = window.addEventListener.bind(window);
  jest
    .spyOn(window, "addEventListener")
    .mockImplementation((type, listener, options) => {
      if (type === "pointerdown") press = listener as typeof press;
      listen(type, listener, options);
    });
  Object.assign(window, {
    ResizeObserver: class {
      observe() {}
      disconnect() {}
    },
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    secret: "frame-secret",
    theme: { mode: "light", variables: {} },
  });
});

beforeEach(() => {
  posted.mockClear();
  // A form in the elicit classes, with no script of its own.
  document.body.innerHTML = `
    <form class="elicit">
      <div class="elicit-header" data-icon><span>Trip details</span></div>
      <div class="elicit-body">
        <div class="elicit-group">
          <label class="elicit-question">Where to?</label>
          <div class="elicit-pills" data-name="city" data-multi="false">
            <button type="button" class="elicit-pill" data-value="Lisbon">Lisbon</button>
            <button type="button" class="elicit-pill" data-value="Porto">Porto</button>
            <button type="button" class="elicit-pill" data-value="Other" data-other>Other</button>
          </div>
          <input type="text" class="elicit-other" data-for="city" hidden>
        </div>
        <div class="elicit-group">
          <label class="elicit-question">What do you enjoy?</label>
          <div class="elicit-pills" data-name="interests" data-multi="true">
            <button type="button" class="elicit-pill" data-value="Food">Food</button>
            <button type="button" class="elicit-pill" data-value="Museums">Museums</button>
          </div>
        </div>
        <div class="elicit-group">
          <input type="date" class="elicit-date" data-name="start_date" value="2027-01-05">
        </div>
      </div>
      <div class="elicit-footer">
        <button type="button" class="elicit-skip">Skip</button>
        <button type="button" class="elicit-submit">Continue</button>
      </div>
    </form>`;
});

const click = (selector: string) => {
  press({ isTrusted: true });
  document.querySelector<HTMLElement>(selector)!.click();
};
const sent = () =>
  posted.mock.calls
    .map(([message]) => message)
    .filter((message) => message.type === "prompt")
    .map((message) => message.text);

test("options toggle, an other option reveals its field, and Continue sends the answers", () => {
  click('[data-value="Lisbon"]');
  click('[data-value="Porto"]');
  expect(
    document
      .querySelector('[data-value="Lisbon"]')!
      .getAttribute("aria-pressed")
  ).toBe("false");
  click('[data-value="Food"]');
  click('[data-value="Museums"]');
  click('[data-value="Other"]');
  const other = document.querySelector<HTMLInputElement>(".elicit-other")!;
  expect(other.hidden).toBe(false);
  other.value = "Sintra";
  click(".elicit-submit");
  expect(sent()).toEqual([
    "Trip details\nCity: Sintra · Interests: Food, Museums · Start date: 2027-01-05",
  ]);
});

test("Skip sends that the user skipped the form", () => {
  click(".elicit-skip");
  expect(sent()).toEqual([
    "Trip details\nSkipped the form; go ahead with the defaults.",
  ]);
});

test("only checked choices and selected options are answers", () => {
  document.body.innerHTML = `
    <form class="elicit">
      <div class="elicit-header"><span>Setup</span></div>
      <input type="radio" data-name="size" value="Small">
      <input type="radio" data-name="size" value="Large" checked>
      <input type="checkbox" data-name="extras" value="Wifi" checked>
      <input type="checkbox" data-name="extras" value="Parking">
      <input type="checkbox" data-name="extras" value="Breakfast" checked>
      <input type="checkbox" data-name="insurance">
      <input type="text" data-name="constructor" value="Ada">
      <select data-name="days" multiple>
        <option value="Mon" selected>Mon</option>
        <option value="Tue">Tue</option>
        <option value="Wed" selected>Wed</option>
      </select>
      <button type="button" class="elicit-submit">Continue</button>
    </form>`;
  click(".elicit-submit");
  expect(sent()).toEqual([
    "Setup\nSize: Large · Extras: Wifi, Breakfast · Constructor: Ada · Days: Mon, Wed",
  ]);
});

test("a web link in an SVG drawing asks to open it", () => {
  document.body.innerHTML = `
    <svg viewBox="0 0 100 40">
      <a href="https://example.com/a"><rect id="plain" width="40" height="40"/></a>
      <a xlink:href="https://example.com/b" xmlns:xlink="http://www.w3.org/1999/xlink"><rect id="xlink" x="50" width="40" height="40"/></a>
    </svg>`;
  document
    .getElementById("plain")!
    .dispatchEvent(
      new MouseEvent("click", { bubbles: true, cancelable: true })
    );
  document
    .getElementById("xlink")!
    .dispatchEvent(
      new MouseEvent("click", { bubbles: true, cancelable: true })
    );
  expect(
    posted.mock.calls
      .map(([message]) => message)
      .filter((message) => message.type === "link")
      .map((message) => message.url)
  ).toEqual(["https://example.com/a", "https://example.com/b"]);
});
