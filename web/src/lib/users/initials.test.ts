import { getUserDisplayName, getUserInitials } from "@/lib/users/svc";

const EMAIL = "zed.young@example.com";

describe("getUserInitials", () => {
  it.each([
    // The nickname, then the name, then the email's username.
    [
      { email: EMAIL, preferred_name: "Al", personal_name: "Alice Smith" },
      "AL",
    ],
    [{ email: EMAIL, personal_name: "Alice Smith" }, "AS"],
    [{ email: EMAIL }, "ZY"],
    [{ email: EMAIL, preferred_name: "  ", personal_name: null }, "ZY"],
    // One word: its first two letters.
    [{ email: EMAIL, personal_name: "Madonna" }, "MA"],
    [{ email: EMAIL, personal_name: "A1b" }, "AB"],
    [{ email: EMAIL, personal_name: "ßeta" }, "SE"],
    [{ email: EMAIL, personal_name: "李明" }, "李明"],
    // More than two words: the first and the last.
    [{ email: EMAIL, personal_name: "María José García López" }, "ML"],
    [{ email: EMAIL, personal_name: "Ludwig van Beethoven" }, "LB"],
    [{ email: EMAIL, personal_name: "  john   doe  " }, "JD"],
    [{ email: EMAIL, personal_name: "Élodie Ñandú" }, "ÉÑ"],
    // A word that does not start with a letter does not count.
    [{ email: EMAIL, personal_name: "Alice 1st" }, "AL"],
    [{ email: EMAIL, personal_name: "42" }, "ZY"],
    // The email's username splits on its separators.
    [{ email: "alice_smith@example.com" }, "AS"],
    [{ email: "alice-b.smith+work@example.com" }, "AW"],
    [{ email: "alice@example.com" }, "AL"],
    [{ email: "a@example.com" }, "A"],
    // A username with no letters gives its first two characters.
    [{ email: "42@example.com" }, "42"],
  ])("%j gives %s", (user, initials) => {
    expect(getUserInitials(user)).toBe(initials);
  });

  it("gives null when the email has no username", () => {
    expect(getUserInitials({ email: "" })).toBeNull();
  });
});

describe("getUserDisplayName", () => {
  it.each([
    [
      { email: EMAIL, preferred_name: "Al", personal_name: "Alice Smith" },
      "Al",
    ],
    [{ email: EMAIL, personal_name: "Alice Smith" }, "Alice Smith"],
    [{ email: EMAIL, preferred_name: " ", personal_name: null }, "zed.young"],
    [{ email: "no-at-sign" }, "no-at-sign"],
  ])("%j gives %s", (user, name) => {
    expect(getUserDisplayName(user)).toBe(name);
  });
});
