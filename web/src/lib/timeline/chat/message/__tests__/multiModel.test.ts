import { Message } from "@/app/app/types";
import {
  chooseImplicitPreferred,
  getMultiModelChildren,
  getUnresolvedMultiModelTurn,
} from "@/lib/timeline/chat/message/multiModel";
import { getLatestMessageChain } from "@/app/app/services/messageTree";

let nextNodeId = 1;

function buildMessage(overrides: Partial<Message>): Message {
  return {
    nodeId: nextNodeId++,
    message: "",
    type: "assistant",
    files: [],
    toolCall: null,
    parentNodeId: null,
    packets: [],
    ...overrides,
  };
}

// Builds a multi-model turn: one response per entry of `models`, in panel
// layout order (first model last).
function buildTurn(
  tree: Map<number, Message>,
  models: (string | { model: string; type: "error" })[],
  options: { parent?: Message; preferredModel?: string } = {}
): { userMessage: Message; responses: Message[] } {
  const userMessage = buildMessage({
    type: "user",
    parentNodeId: options.parent?.nodeId ?? null,
    messageId: nextNodeId * 100,
  });
  const responses = models.map((entry) => {
    const model = typeof entry === "string" ? entry : entry.model;
    return buildMessage({
      type: typeof entry === "string" ? "assistant" : "error",
      parentNodeId: userMessage.nodeId,
      messageId: nextNodeId * 100,
      overridden_model: model,
      modelDisplayName: model,
      isMultiModelResponse: true,
    });
  });
  userMessage.childrenNodeIds = responses.map((r) => r.nodeId);
  const preferred = responses.find(
    (r) => r.overridden_model === options.preferredModel
  );
  userMessage.preferredResponseId = preferred?.messageId ?? null;
  userMessage.latestChildNodeId =
    preferred?.nodeId ?? responses.at(-1)?.nodeId ?? null;
  if (options.parent) {
    options.parent.childrenNodeIds = [
      ...(options.parent.childrenNodeIds ?? []),
      userMessage.nodeId,
    ];
    options.parent.latestChildNodeId = userMessage.nodeId;
  }
  tree.set(userMessage.nodeId, userMessage);
  responses.forEach((r) => tree.set(r.nodeId, r));
  return { userMessage, responses };
}

// The production chain walk, so tests exercise the same traversal onSubmit
// feeds the helpers.
const chainOf = getLatestMessageChain;

beforeEach(() => {
  nextNodeId = 1;
});

describe("getMultiModelChildren", () => {
  it("returns the marked assistant and error answers in order", () => {
    const tree = new Map<number, Message>();
    const { userMessage, responses } = buildTurn(tree, [
      "gpt-6-sol",
      { model: "claude-opus-5", type: "error" },
    ]);
    expect(getMultiModelChildren(userMessage, tree)).toEqual(responses);
  });

  it("treats regenerations as versions, even when each names its model", () => {
    const tree = new Map<number, Message>();
    const userMessage = buildMessage({ type: "user" });
    const regenerated = ["gpt-6-sol", "claude-opus-5"].map((model) =>
      buildMessage({
        type: "assistant",
        parentNodeId: userMessage.nodeId,
        overridden_model: model,
        modelDisplayName: model,
      })
    );
    userMessage.childrenNodeIds = regenerated.map((r) => r.nodeId);
    tree.set(userMessage.nodeId, userMessage);
    regenerated.forEach((r) => tree.set(r.nodeId, r));
    expect(getMultiModelChildren(userMessage, tree)).toBeNull();
  });

  it("keeps an unmarked regeneration of a multi-model turn as a panel", () => {
    const tree = new Map<number, Message>();
    const { userMessage, responses } = buildTurn(tree, [
      "gpt-6-sol",
      "claude-opus-5",
    ]);
    const regenerated = buildMessage({
      type: "assistant",
      parentNodeId: userMessage.nodeId,
      overridden_model: "gpt-6-sol",
      modelDisplayName: "gpt-6-sol",
    });
    userMessage.childrenNodeIds = [
      ...(userMessage.childrenNodeIds ?? []),
      regenerated.nodeId,
    ];
    tree.set(regenerated.nodeId, regenerated);
    expect(getMultiModelChildren(userMessage, tree)).toEqual([
      ...responses,
      regenerated,
    ]);
  });
});

describe("getUnresolvedMultiModelTurn", () => {
  it("finds the last turn when no preferred response is set", () => {
    const tree = new Map<number, Message>();
    const { userMessage, responses } = buildTurn(tree, [
      "gpt-6-sol",
      "claude-opus-5",
    ]);
    const turn = getUnresolvedMultiModelTurn(chainOf(tree), tree);
    expect(turn?.userMessage).toBe(userMessage);
    expect(turn?.responses).toEqual(responses);
  });

  it("returns null once a preferred response exists", () => {
    const tree = new Map<number, Message>();
    buildTurn(tree, ["gpt-6-sol", "claude-opus-5"], {
      preferredModel: "gpt-6-sol",
    });
    expect(getUnresolvedMultiModelTurn(chainOf(tree), tree)).toBeNull();
  });

  it("returns null for single-model turns", () => {
    const tree = new Map<number, Message>();
    buildTurn(tree, ["gpt-6-sol"]);
    expect(getUnresolvedMultiModelTurn(chainOf(tree), tree)).toBeNull();
  });

  it("returns null when the chain continues past the turn", () => {
    const tree = new Map<number, Message>();
    const { responses } = buildTurn(tree, ["gpt-6-sol", "claude-opus-5"]);
    const answered = responses.at(-1)!;
    const results = buildMessage({
      type: "agent_results",
      parentNodeId: answered.nodeId,
    });
    const followUp = buildMessage({ parentNodeId: results.nodeId });
    answered.childrenNodeIds = [results.nodeId];
    answered.latestChildNodeId = results.nodeId;
    results.childrenNodeIds = [followUp.nodeId];
    results.latestChildNodeId = followUp.nodeId;
    tree.set(results.nodeId, results);
    tree.set(followUp.nodeId, followUp);
    expect(getUnresolvedMultiModelTurn(chainOf(tree), tree)).toBeNull();
  });
});

describe("chooseImplicitPreferred", () => {
  it("keeps the model preferred in the previous turn", () => {
    const tree = new Map<number, Message>();
    const first = buildTurn(tree, ["gemini-3", "gpt-6-sol"], {
      preferredModel: "gemini-3",
    });
    const second = buildTurn(tree, ["gemini-3", "gpt-6-sol"], {
      parent: first.responses[0],
    });
    const turn = getUnresolvedMultiModelTurn(chainOf(tree), tree)!;
    expect(chooseImplicitPreferred(chainOf(tree), tree, turn)).toBe(
      second.responses[0]
    );
  });

  it("falls back to the first model (last child) without a prior preference", () => {
    const tree = new Map<number, Message>();
    const { responses } = buildTurn(tree, ["gemini-3", "gpt-6-sol"]);
    const turn = getUnresolvedMultiModelTurn(chainOf(tree), tree)!;
    expect(chooseImplicitPreferred(chainOf(tree), tree, turn)).toBe(
      responses[1]
    );
  });

  it("falls back to the first model when the prior model did not answer this turn", () => {
    const tree = new Map<number, Message>();
    const first = buildTurn(tree, ["gemini-3", "gpt-6-sol"], {
      preferredModel: "gemini-3",
    });
    const second = buildTurn(tree, ["claude-opus-5", "gpt-6-sol"], {
      parent: first.responses[0],
    });
    const turn = getUnresolvedMultiModelTurn(chainOf(tree), tree)!;
    expect(chooseImplicitPreferred(chainOf(tree), tree, turn)).toBe(
      second.responses[1]
    );
  });

  it("prefers the response in view over the prior turn's model", () => {
    const tree = new Map<number, Message>();
    const first = buildTurn(tree, ["gemini-3", "gpt-6-sol"], {
      preferredModel: "gemini-3",
    });
    const second = buildTurn(tree, ["gemini-3", "gpt-6-sol"], {
      parent: first.responses[0],
    });
    const turn = getUnresolvedMultiModelTurn(chainOf(tree), tree)!;
    expect(
      chooseImplicitPreferred(
        chainOf(tree),
        tree,
        turn,
        second.responses[1]!.messageId!
      )
    ).toBe(second.responses[1]);
  });

  it("ignores a visible id that matches no candidate", () => {
    const tree = new Map<number, Message>();
    const { responses } = buildTurn(tree, ["gemini-3", "gpt-6-sol"]);
    const turn = getUnresolvedMultiModelTurn(chainOf(tree), tree)!;
    expect(chooseImplicitPreferred(chainOf(tree), tree, turn, 999999)).toBe(
      responses[1]
    );
  });

  it("never assumes an errored response", () => {
    const tree = new Map<number, Message>();
    const { responses } = buildTurn(tree, [
      "gemini-3",
      { model: "gpt-6-sol", type: "error" },
    ]);
    const turn = getUnresolvedMultiModelTurn(chainOf(tree), tree)!;
    expect(chooseImplicitPreferred(chainOf(tree), tree, turn)).toBe(
      responses[0]
    );
  });

  it("returns null when every response errored", () => {
    const tree = new Map<number, Message>();
    buildTurn(tree, [
      { model: "gemini-3", type: "error" },
      { model: "gpt-6-sol", type: "error" },
    ]);
    const turn = getUnresolvedMultiModelTurn(chainOf(tree), tree)!;
    expect(chooseImplicitPreferred(chainOf(tree), tree, turn)).toBeNull();
  });
});
