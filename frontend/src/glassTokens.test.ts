import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const srcDir = dirname(fileURLToPath(import.meta.url));
const css = readFileSync(join(srcDir, "workstation-glass.css"), "utf8");

const TOKENS: Record<string, string> = {
  "--glass-ink": "#122d42",
  "--glass-secondary": "#304b60",
  "--glass-muted": "#405c71",
  "--glass-accent": "#0088ff",
  "--glass-tray": "#e3f1fa",
};

const LOW_CONTRAST_TEXT = /color\s*:\s*(#(?:999|aaa|bbb|ccc|ddd|888|777)\b|#(?:[89a-cC][89a-fA-F]{2})\b)/;

describe("glass tokens", () => {
  it("defines shared ink roles in workstation-glass.css", () => {
    for (const [name, value] of Object.entries(TOKENS)) {
      expect(css).toMatch(new RegExp(`${name}:\\s*${value}`, "i"));
    }
  });

  it("does not use low-contrast gray as text color in the glass shell", () => {
    const scoped = css.split(/\{|\n/).join("\n");
    expect(scoped).not.toMatch(LOW_CONTRAST_TEXT);
  });
});
