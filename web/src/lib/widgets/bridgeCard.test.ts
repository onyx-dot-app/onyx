/**
 * @jest-environment jsdom
 */
import { WIDGET_BRIDGE_SCRIPT } from "@/lib/widgets/bridge";

test("a card's document gives the card its question, its values and the app's calls", () => {
  jest.useFakeTimers();
  const post = jest.fn();
  const drawDiagram = jest.fn();
  Object.assign(window, {
    drawDiagram,
    ReactNativeWebView: { postMessage: post },
    ResizeObserver: class {
      observe() {}
    },
  });
  new Function(`return (${WIDGET_BRIDGE_SCRIPT})`)()({
    native: true,
    secret: "card-secret",
    theme: { mode: "light", variables: {} },
    diagram: "<card/>",
    question: "How many?",
    cardState: '[["n",1]]',
  });
  document.dispatchEvent(new Event("DOMContentLoaded"));
  const host = drawDiagram.mock.calls[0]![2];
  expect(host).toMatchObject({ question: "How many?", state: '[["n",1]]' });
  host.save('[["n",2]]');
  expect(JSON.parse(post.mock.lastCall![0])).toEqual({
    secret: "card-secret",
    type: "cardState",
    json: '[["n",2]]',
  });
  // Only a user action can open the share sheet.
  const calls = post.mock.calls.length;
  host.saveCsv("chart.csv", "a,1");
  expect(post).toHaveBeenCalledTimes(calls);
  jest.useRealTimers();
});
