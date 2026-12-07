import { beforeEach, jest } from "@jest/globals";

const secureStoreMock = jest.requireMock("expo-secure-store") as {
  __resetSecureStore: () => void;
};

beforeEach(() => {
  secureStoreMock.__resetSecureStore();
  jest.clearAllMocks();
});
