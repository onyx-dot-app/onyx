import React from "react";
import { fireEvent, render, screen, setupUser } from "@tests/setup/test-utils";
import SimpleModelSelector, {
  SERVER_SEARCH_DEBOUNCE_MS,
} from "@/lib/languageModels/components/SimpleModelSelector";
import type {
  ModelOptionProvider,
  ModelPaging,
} from "@/lib/languageModels/types";

// The listbox renders through a portal; keep it inside the test container.
jest.mock("react-dom", () => ({
  ...jest.requireActual("react-dom"),
  createPortal: (node: React.ReactNode) => node,
}));
Element.prototype.scrollIntoView = jest.fn();

const providers: ModelOptionProvider[] = [
  {
    id: 1,
    name: "OpenAI",
    provider: "openai",
    model_configurations: [
      {
        id: 11,
        name: "gpt-6-sol",
        is_enabled: true,
        max_input_tokens: null,
        supports_image_input: true,
        supports_reasoning: false,
        display_name: "GPT-6 Sol",
      },
      {
        id: 12,
        name: "gpt-6-luna",
        is_enabled: true,
        max_input_tokens: null,
        supports_image_input: false,
        supports_reasoning: false,
        display_name: "GPT-6 Luna",
      },
    ],
  },
];

describe("SimpleModelSelector", () => {
  test("uses a supplied empty-state label without changing model selection", async () => {
    const handleChange = jest.fn();
    const user = setupUser();
    render(
      <SimpleModelSelector
        providers={providers}
        value={null}
        placeholder="Use chat model"
        onChange={handleChange}
      />
    );
    const selector = screen.getByRole("combobox", { name: "Use chat model" });
    expect(selector).toHaveValue("");
    await user.click(selector);
    await user.click(screen.getByRole("option", { name: /GPT-6 Sol/ }));
    expect(handleChange).toHaveBeenCalledWith(11);
  });

  test("nullable: nothing chosen shows the placeholder, never a fallback model", () => {
    render(
      <SimpleModelSelector
        nullable
        providers={providers}
        value={null}
        onChange={jest.fn()}
      />
    );
    expect(screen.getByRole("combobox", { name: "Select model" })).toHaveValue(
      ""
    );
  });

  test("shows the chosen model and emits the picked id", async () => {
    const handleChange = jest.fn();
    const user = setupUser();
    render(
      <SimpleModelSelector
        providers={providers}
        value={11}
        onChange={handleChange}
      />
    );
    expect(screen.getByRole("combobox")).toHaveValue("GPT-6 Sol");

    await user.click(screen.getByRole("combobox"));
    expect(screen.queryByText("OpenAI")).not.toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "Search" })).toHaveFocus();
    await user.click(screen.getByRole("option", { name: /GPT-6 Luna/ }));
    expect(handleChange).toHaveBeenCalledWith(12);
  });

  test("shows the fallback row for a chosen model the listing has not loaded", () => {
    render(
      <SimpleModelSelector
        providers={providers}
        value={99}
        selectedFallback={{ value: "99", title: "Claude Opus" }}
        onChange={jest.fn()}
      />
    );
    expect(screen.getByRole("combobox")).toHaveValue("Claude Opus");
  });

  test("non-nullable: re-picking the chosen model changes nothing", async () => {
    const handleChange = jest.fn();
    const user = setupUser();
    render(
      <SimpleModelSelector
        providers={providers}
        value={11}
        onChange={handleChange}
      />
    );
    await user.click(screen.getByRole("combobox"));
    await user.click(screen.getByRole("option", { name: /GPT-6 Sol/ }));
    expect(handleChange).not.toHaveBeenCalled();
    expect(screen.getByRole("combobox")).toHaveValue("GPT-6 Sol");
  });

  test("nullable: re-picking the chosen model clears it", async () => {
    const handleChange = jest.fn();
    const user = setupUser();
    render(
      <SimpleModelSelector
        nullable
        providers={providers}
        value={11}
        onChange={handleChange}
      />
    );
    await user.click(screen.getByRole("combobox"));
    await user.click(screen.getByRole("option", { name: /GPT-6 Sol/ }));
    expect(handleChange).toHaveBeenCalledWith(null);
  });

  test("groups several providers under foldable dividers, the chosen one open", async () => {
    const user = setupUser();
    const two: ModelOptionProvider[] = [
      ...providers,
      {
        id: 2,
        name: null,
        provider: "anthropic",
        model_configurations: [
          {
            id: 21,
            name: "claude-sonnet-4",
            is_enabled: true,
            max_input_tokens: null,
            supports_image_input: false,
            supports_reasoning: false,
            display_name: "Claude Sonnet 4",
          },
        ],
      },
    ];
    render(
      <SimpleModelSelector providers={two} value={21} onChange={jest.fn()} />
    );
    await user.click(screen.getByRole("combobox"));
    expect(screen.getByText("OpenAI")).toBeInTheDocument();
    expect(screen.getByText("Claude")).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: /Claude Sonnet 4/ })
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("option", { name: /GPT-6 Sol/ })
    ).not.toBeInTheDocument();
  });

  test("grouped=false renders every provider's models flat", async () => {
    const user = setupUser();
    render(
      <SimpleModelSelector
        providers={providers}
        value={11}
        onChange={jest.fn()}
        grouped={false}
      />
    );
    await user.click(screen.getByRole("combobox"));
    expect(screen.queryByText("OpenAI")).not.toBeInTheDocument();
    expect(screen.getAllByRole("option")).toHaveLength(2);
  });

  test("globalDefault: null shows the Global Default row, which names the fallback", async () => {
    const handleChange = jest.fn();
    const user = setupUser();
    render(
      <SimpleModelSelector
        nullable
        globalDefault={{ description: "GPT-6 Sol" }}
        providers={providers}
        value={null}
        onChange={handleChange}
      />
    );
    expect(screen.getByRole("combobox")).toHaveValue("Global Default");

    await user.click(screen.getByRole("combobox"));
    const row = screen.getByRole("option", { name: /Global Default/ });
    expect(row).toHaveTextContent("GPT-6 Sol");
    await user.click(row);
    expect(handleChange).not.toHaveBeenCalled();
  });

  test("globalDefault: picking a model emits its id, picking the row emits null", async () => {
    const handleChange = jest.fn();
    const user = setupUser();
    const { rerender } = render(
      <SimpleModelSelector
        nullable
        globalDefault={{}}
        providers={providers}
        value={null}
        onChange={handleChange}
      />
    );
    await user.click(screen.getByRole("combobox"));
    await user.click(screen.getByRole("option", { name: /GPT-6 Luna/ }));
    expect(handleChange).toHaveBeenLastCalledWith(12);

    rerender(
      <SimpleModelSelector
        nullable
        globalDefault={{}}
        providers={providers}
        value={12}
        onChange={handleChange}
      />
    );
    expect(screen.getByRole("combobox")).toHaveValue("GPT-6 Luna");
    await user.click(screen.getByRole("combobox"));
    await user.click(screen.getByRole("option", { name: /Global Default/ }));
    expect(handleChange).toHaveBeenLastCalledWith(null);
  });

  test("disabled: the field does not open", async () => {
    const user = setupUser();
    render(
      <SimpleModelSelector
        providers={providers}
        value={11}
        onChange={jest.fn()}
        disabled
      />
    );
    await user.click(screen.getByRole("combobox"));
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
  });

  test("modelPaging: the end of the list loads more, a miss searches the server", async () => {
    jest.useFakeTimers();
    const user = setupUser({ advanceTimers: jest.advanceTimersByTime });
    const modelPaging: ModelPaging = {
      hasMore: true,
      isLoading: false,
      loadMore: jest.fn().mockResolvedValue(true),
      search: jest.fn().mockResolvedValue(true),
      searchHasMore: false,
      loadMoreSearch: jest.fn().mockResolvedValue(undefined),
    };
    try {
      render(
        <SimpleModelSelector
          providers={providers}
          value={11}
          onChange={jest.fn()}
          modelPaging={modelPaging}
        />
      );
      await user.click(screen.getByRole("combobox"));
      // jsdom lays nothing out, so any scroll lands at the end of the rows.
      fireEvent.scroll(screen.getByRole("listbox"));
      expect(modelPaging.loadMore).toHaveBeenCalledTimes(1);
      expect(modelPaging.loadMore).toHaveBeenCalledWith([1]);

      const search = screen.getByRole("searchbox", { name: "Search" });
      await user.type(search, "gpt");
      jest.advanceTimersByTime(SERVER_SEARCH_DEBOUNCE_MS);
      expect(modelPaging.search).not.toHaveBeenCalled();

      await user.clear(search);
      await user.type(search, "claude");
      jest.advanceTimersByTime(SERVER_SEARCH_DEBOUNCE_MS);
      expect(modelPaging.search).toHaveBeenCalledWith("claude");

      // Clearing forgets the query, so the same miss searches again.
      await user.clear(search);
      await user.type(search, "claude");
      jest.advanceTimersByTime(SERVER_SEARCH_DEBOUNCE_MS);
      expect(modelPaging.search).toHaveBeenCalledTimes(2);
    } finally {
      jest.useRealTimers();
    }
  });

  test("capabilities: a model passes with any listed capability, from one flat list", async () => {
    const handleChange = jest.fn();
    const user = setupUser();
    const mixed: ModelOptionProvider[] = [
      ...providers,
      {
        id: 2,
        name: "Decisions",
        provider: "openai",
        model_configurations: [
          {
            id: 21,
            name: "router-small",
            is_enabled: true,
            max_input_tokens: null,
            supports_image_input: false,
            supports_reasoning: false,
            supports_chat: false,
            supports_decisions: true,
            display_name: "Router Small",
          },
        ],
      },
    ];
    const { rerender } = render(
      <SimpleModelSelector
        providers={mixed}
        value={null}
        grouped={false}
        onChange={handleChange}
      />
    );
    await user.click(screen.getByRole("combobox"));
    expect(
      screen.queryByRole("option", { name: /Router Small/ })
    ).not.toBeInTheDocument();
    await user.keyboard("{Escape}");

    rerender(
      <SimpleModelSelector
        providers={mixed}
        value={null}
        grouped={false}
        capabilities={["chat", "decision"]}
        onChange={handleChange}
      />
    );
    await user.click(screen.getByRole("combobox"));
    await user.click(screen.getByRole("option", { name: /Router Small/ }));
    expect(handleChange).toHaveBeenCalledWith(21);
  });

  test("no model passes: the list says so, under any other rows", async () => {
    const user = setupUser();
    render(
      <SimpleModelSelector
        nullable
        globalDefault={{ label: "Chat Default" }}
        providers={providers}
        capabilities={["image"]}
        value={null}
        onChange={jest.fn()}
      />
    );
    await user.click(screen.getByRole("combobox"));
    expect(
      screen.getByRole("option", { name: /Chat Default/ })
    ).toBeInTheDocument();
    expect(
      screen.getByText("No models support this feature.")
    ).toBeInTheDocument();
  });

  test("says the caller's reason when no model passes, under any other rows", async () => {
    const user = setupUser();
    render(
      <SimpleModelSelector
        nullable
        globalDefault={{ label: "Chat Default" }}
        providers={[]}
        value={null}
        emptyText="Select an available agent to see its models."
        onChange={jest.fn()}
      />
    );
    await user.click(screen.getByRole("combobox"));
    expect(
      screen.getByText("Select an available agent to see its models.")
    ).toBeInTheDocument();
    expect(
      screen.queryByText("No models support this feature.")
    ).not.toBeInTheDocument();
  });

  test("renders an empty list without options", async () => {
    const user = setupUser();
    render(
      <SimpleModelSelector
        nullable
        providers={[]}
        value={null}
        onChange={jest.fn()}
      />
    );
    await user.click(screen.getByRole("combobox"));
    expect(screen.queryByRole("option")).not.toBeInTheDocument();
    expect(
      screen.getByText("No models support this feature.")
    ).toBeInTheDocument();
  });
});
