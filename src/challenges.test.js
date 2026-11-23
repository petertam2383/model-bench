import test from "node:test";
import assert from "node:assert/strict";
import {
  CHALLENGES,
  DEFAULT_SUBJECT,
  buildPrompt,
  extractSvg,
  svgDataUrl,
} from "./challenges.js";

test("every challenge is an SVG-only prompt with a {subject} slot", () => {
  for (const c of CHALLENGES) {
    assert.ok(c.id && c.label);
    assert.ok(c.template.includes("{subject}"), c.id);
    assert.match(c.template, /<svg>/);
    assert.match(c.template, /ONLY the SVG/i);
  }
});

test("buildPrompt substitutes the subject everywhere", () => {
  const prompt = buildPrompt("anim-walk", "一隻貓");
  assert.ok(prompt.includes("一隻貓 walking"));
  assert.ok(!prompt.includes("{subject}"));
});

test("buildPrompt falls back to the default subject and rejects unknown ids", () => {
  assert.ok(buildPrompt("anim-bicycle", "").includes(DEFAULT_SUBJECT));
  assert.ok(buildPrompt("anim-bicycle", "   ").includes(DEFAULT_SUBJECT));
  assert.equal(buildPrompt("no-such-challenge", "x"), null);
});

test("extractSvg finds a bare svg", () => {
  const svg = '<svg viewBox="0 0 10 10"><rect/></svg>';
  assert.equal(extractSvg(svg), svg);
});

test("extractSvg ignores prose and code fences around the svg", () => {
  const content = 'Here you go:\n```svg\n<svg><circle/></svg>\n```\nHope that helps!';
  assert.equal(extractSvg(content), "<svg><circle/></svg>");
});

test("extractSvg keeps nested svg elements whole", () => {
  const content = '<svg><g><svg><rect/></svg></g></svg>';
  assert.equal(extractSvg(content), content);
});

test("extractSvg returns null when there is no complete svg", () => {
  assert.equal(extractSvg("just text"), null);
  assert.equal(extractSvg("<svg><rect/>"), null);
  assert.equal(extractSvg("</svg><svg/>"), null);
  assert.equal(extractSvg(null), null);
  assert.equal(extractSvg(undefined), null);
});

test("svgDataUrl percent-encodes markup and non-ASCII", () => {
  const url = svgDataUrl('<svg><text>#貓\n</text></svg>');
  assert.ok(url.startsWith("data:image/svg+xml;charset=utf-8,"));
  assert.ok(!url.includes("#"));
  assert.ok(!url.includes("\n"));
  assert.ok(url.includes(encodeURIComponent("貓")));
});
