// SEC-03 (H-1, L-6; Р75, Р93, Р109): the HTML template loads no third-party script.
// Taken from claude/sec-03-emergent-removal without its CSP case: the Content-Security-Policy
// comes with that branch (it needs the craco and print-window changes there).
const fs = require("fs");
const path = require("path");

const html = fs.readFileSync(path.join(__dirname, "../../../public/index.html"), "utf8");

test("no external <script src> and no remote loader of the former template", () => {
  expect(html).not.toMatch(/<script[^>]*\bsrc=/i);
  expect(html).not.toMatch(/createElement\(\s*['"]script/i);
  expect(html.toLowerCase()).not.toContain("emergent");
  expect(html).not.toContain("debug-monitor");
  expect(html).not.toContain("cdn.tailwindcss.com");
});

test("title and description are BEG_Work", () => {
  expect(html).toContain("<title>BEG_Work</title>");
  expect(html).toMatch(/<meta name="description" content="BEG_Work"/);
});
