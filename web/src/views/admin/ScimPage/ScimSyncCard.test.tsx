import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import ScimSyncCard from "@/views/admin/ScimPage/ScimSyncCard";

function renderCard(hasToken: boolean) {
  render(
    <ScimSyncCard
      hasToken={hasToken}
      isConnected={false}
      lastUsedAt={null}
      idpDomain={null}
      isSubmitting={false}
      onGenerate={jest.fn()}
      onRegenerate={jest.fn()}
    />
  );
}

describe("ScimSyncCard", () => {
  it.each([false, true])(
    "shows the SCIM base URL of this origin when hasToken is %s",
    async (hasToken) => {
      renderCard(hasToken);

      expect(
        await screen.findByDisplayValue(`${window.location.origin}/scim/v2`)
      ).toHaveAccessibleName("SCIM Base URL");
      expect(
        screen.getByRole("button", { name: "Copy SCIM base URL" })
      ).toBeInTheDocument();
    }
  );

  it("copies the SCIM base URL", async () => {
    const user = setupUser();
    const writeText = jest
      .spyOn(navigator.clipboard, "writeText")
      .mockResolvedValue();
    renderCard(true);
    const baseUrl = `${window.location.origin}/scim/v2`;
    await screen.findByDisplayValue(baseUrl);

    await user.click(
      screen.getByRole("button", { name: "Copy SCIM base URL" })
    );

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(baseUrl));
  });
});
