import { connectorConfigs } from "@/lib/connectors/connectors";
import { ValidSources } from "@/lib/connectors/types/source";
import {
  connectorConfigFromForm,
  createConnectorInitialValues,
} from "@/lib/connectors/utils";

const configuration = connectorConfigs[ValidSources.Directory];

function directoryConfig(
  overrides: Record<string, unknown> = {}
): Record<string, unknown> {
  return connectorConfigFromForm(
    ValidSources.Directory,
    configuration,
    {
      root_directory: "/data/documents",
      recursive: true,
      exclude_hidden: true,
      max_file_size_mb: 512,
      max_directories_per_batch: 1000,
      file_extensions: [],
      include_patterns: [],
      exclude_patterns: [],
      ...overrides,
    },
    new Set()
  );
}

describe("directory file_extensions in the config payload", () => {
  it("is left out for the empty default list, so the backend applies", () => {
    const initialValues = createConnectorInitialValues(ValidSources.Directory);
    expect(initialValues.file_extensions).toEqual([]);

    const config = directoryConfig();

    expect(Object.hasOwn(config, "file_extensions")).toBe(false);
    expect(config).toEqual({
      root_directory: "/data/documents",
      recursive: true,
      exclude_hidden: true,
      max_file_size_mb: 512,
      max_directories_per_batch: 1000,
      include_patterns: [],
      exclude_patterns: [],
    });
  });

  it("is left out when an admin clears the stored filter", () => {
    const config = directoryConfig({ file_extensions: ["", "   "] });

    expect(Object.hasOwn(config, "file_extensions")).toBe(false);
  });

  it("stays an explicit filter when entries are present", () => {
    const config = directoryConfig({ file_extensions: [".pdf", ".docx"] });

    expect(config).toEqual({
      root_directory: "/data/documents",
      recursive: true,
      exclude_hidden: true,
      max_file_size_mb: 512,
      max_directories_per_batch: 1000,
      file_extensions: [".pdf", ".docx"],
      include_patterns: [],
      exclude_patterns: [],
    });
  });
});
