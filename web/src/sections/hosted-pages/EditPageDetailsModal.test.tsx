import { useEffect } from "react";
import useSWR from "swr";
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { useCreateModal } from "@opal/components";
import { toast } from "@opal/layouts";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import EditPageDetailsModal from "@/sections/hosted-pages/EditPageDetailsModal";

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const DETAILS = `/api/chat/pages/${ARTIFACT_ID}/details`;
const PINNED = "/api/chat/pinned-pages";

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

interface HarnessProps {
  onSaved: (title: string) => void;
}

function Harness({ onSaved }: HarnessProps) {
  // The sidebar's read of the pinned list.
  useSWR(SWR_KEYS.pinnedHostedPages, errorHandlingFetcher);
  // `toggle` keeps its identity, so the dialog opens once and can close.
  const { toggle, Provider } = useCreateModal();
  useEffect(() => {
    toggle(true);
  }, [toggle]);
  return (
    <Provider>
      <EditPageDetailsModal
        artifactId={ARTIFACT_ID}
        title="Board"
        onSaved={onSaved}
      />
    </Provider>
  );
}

describe("EditPageDetailsModal", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;
  let detailsResponse: () => Response;
  const onSaved = jest.fn();

  beforeEach(() => {
    onSaved.mockClear();
    detailsResponse = () => json(null);
    fetchMock = jest
      .spyOn(global, "fetch")
      .mockImplementation(async (url) =>
        url === DETAILS ? detailsResponse() : json([])
      );
  });

  afterEach(() => jest.restoreAllMocks());

  async function open() {
    render(<Harness onSaved={onSaved} />);
    await act(async () => {});
    return {
      field: await screen.findByRole("textbox", { name: "Title" }),
      save: screen.getByRole("button", { name: "Save" }),
    };
  }

  const reads = (url: string) =>
    fetchMock.mock.calls.filter(([called]) => called === url).length;

  test("Save is off for the title that the page has and for a blank one", async () => {
    const { field, save } = await open();
    const user = setupUser();
    expect(field).toHaveValue("Board");
    expect(field).toHaveAttribute("maxlength", "200");
    expect(save).toBeDisabled();
    await user.type(field, "  ");
    expect(save).toBeDisabled();
    await user.clear(field);
    await user.type(field, "   ");
    expect(save).toBeDisabled();
    await user.type(field, "Plan");
    expect(save).toBeEnabled();
    expect(reads(DETAILS)).toBe(0);
  });

  test("a save sends the trimmed title, reads the pinned list again and closes", async () => {
    const { field, save } = await open();
    const user = setupUser();
    expect(reads(PINNED)).toBe(1);
    await user.clear(field);
    await user.type(field, " Plan ");
    await user.click(save);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(fetchMock).toHaveBeenCalledWith(DETAILS, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "Plan" }),
    });
    expect(onSaved).toHaveBeenCalledWith("Plan");
    await waitFor(() => expect(reads(PINNED)).toBe(2));
  });

  test("Enter saves", async () => {
    const { field } = await open();
    await setupUser().type(field, " 2{Enter}");
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith("Board 2"));
  });

  test("Cancel saves nothing", async () => {
    const { field } = await open();
    const user = setupUser();
    await user.type(field, " 2");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(reads(DETAILS)).toBe(0);
    expect(onSaved).not.toHaveBeenCalled();
  });

  test("a save that the server refuses says so and keeps the dialog open", async () => {
    const toastError = jest.spyOn(toast, "error");
    detailsResponse = () => json({ detail: "" }, 500);
    const { field, save } = await open();
    const user = setupUser();
    await user.type(field, " 2");
    await user.click(save);
    await act(async () => {});
    expect(toastError).toHaveBeenCalledWith("Could not save the details");
    expect(screen.getByRole("dialog")).toBeVisible();
    expect(onSaved).not.toHaveBeenCalled();
    expect(reads(PINNED)).toBe(1);
    expect(save).toBeEnabled();
  });
});
