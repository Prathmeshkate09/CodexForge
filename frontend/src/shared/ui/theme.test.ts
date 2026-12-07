import { describe, expect, it } from "vitest";

import { resolveTheme } from "./theme";

describe("resolveTheme", () => {
  it("follows system preference when stored preference is light dark", () => {
    expect(resolveTheme("light dark", "light")).toBe("light");
    expect(resolveTheme("light dark", "dark")).toBe("dark");
  });

  it("honors explicit light or dark overrides", () => {
    expect(resolveTheme("dark", "light")).toBe("dark");
    expect(resolveTheme("light", "dark")).toBe("light");
  });
});
