import { ValidSources } from "@/lib/connectors/types/source";
import { getSourceMetadata, sourceMatchesSearch } from "@/lib/connectors/utils";

describe("sourceMatchesSearch", () => {
  const adls = getSourceMetadata(ValidSources.AzureDatalake);

  it.each(["a", "ad", "adl", "ADLS", "adls"])(
    "matches Azure Data Lake Storage by the alias prefix %s",
    (term) => {
      expect(sourceMatchesSearch(adls, term)).toBe(true);
    }
  );

  it("matches the display name and category", () => {
    expect(sourceMatchesSearch(adls, "data lake")).toBe(true);
    expect(sourceMatchesSearch(adls, "storage")).toBe(true);
  });

  it("does not match an unrelated term", () => {
    expect(sourceMatchesSearch(adls, "gcs")).toBe(false);
  });

  it("matches the other storage aliases", () => {
    expect(sourceMatchesSearch(getSourceMetadata(ValidSources.S3), "aws")).toBe(
      true
    );
    expect(
      sourceMatchesSearch(
        getSourceMetadata(ValidSources.GoogleCloudStorage),
        "gcs"
      )
    ).toBe(true);
  });
});
