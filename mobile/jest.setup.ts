import { beforeEach, jest } from "@jest/globals";

// requireMock reaches the manual mock's test-only reset helper, bypassing the real module's types.
const secureStoreMock = jest.requireMock("expo-secure-store") as {
  __resetSecureStore: () => void;
};

beforeEach(() => {
  secureStoreMock.__resetSecureStore();
  jest.clearAllMocks();
});

// Native modules are absent in Jest. Frame tests supply the message transport.
jest.mock("react-native-webview", () => ({
  WebView:
    jest.requireActual<typeof import("react-native")>("react-native").View,
}));
