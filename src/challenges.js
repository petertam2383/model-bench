// Built-in prompt set for the animated-SVG capability test: the
// "pelican riding a bicycle" benchmark pattern, but the rider is
// configurable and the drawing must move.

export const DEFAULT_SUBJECT = "一個機械人";

const COMMON_RULES = `Requirements:
- Output ONLY the SVG markup: a single <svg> element, no explanation, no code fences.
- The animation must actually move and loop continuously, using SMIL (<animate>, <animateTransform>) or CSS keyframes in a <style> block.
- Roughly 400x300 viewBox, flat cartoon style, plain background.
- The subject must be clearly recognisable, not abstract shapes.`;

export const CHALLENGES = [
  {
    id: "anim-bicycle",
    label: "動圖：踩單車",
    template: `Create one self-contained animated SVG of {subject} riding a bicycle.

${COMMON_RULES}
- The wheels visibly spin, the pedals and the rider's legs pump, and the background scrolls so the bicycle appears to move forward.`,
  },
  {
    id: "anim-walk",
    label: "動圖：走路",
    template: `Create one self-contained animated SVG of {subject} walking.

${COMMON_RULES}
- The legs alternate stepping, the arms swing in opposition, the body bobs slightly, and the ground scrolls so the {subject} appears to move forward.`,
  },
  {
    id: "anim-bicycle-walk",
    label: "動圖：單車⇄走路切換",
    template: `Create one self-contained animated SVG of {subject} that alternates between riding a bicycle and walking.

${COMMON_RULES}
- Each loop contains BOTH modes: the {subject} rides a bicycle (wheels spinning, legs pedaling), then switches to walking (legs stepping, arms swinging), then back.
- The switch must be visible in the animation itself (e.g. the bicycle rolls in or out of frame), not a hidden jump cut.`,
  },
];

// Returns null for unknown ids so callers can leave a custom prompt alone.
export function buildPrompt(challengeId, subject) {
  const challenge = CHALLENGES.find((c) => c.id === challengeId);
  if (!challenge) return null;
  const who = String(subject ?? "").trim() || DEFAULT_SUBJECT;
  return challenge.template.replaceAll("{subject}", who);
}

// Pulls the first <svg>...</svg> out of a reply that may carry prose or
// code fences. Uses the last closing tag so nested <svg> elements survive.
// Truncated output (no </svg>) returns null — the raw text still shows.
export function extractSvg(content) {
  if (typeof content !== "string") return null;
  const start = content.indexOf("<svg");
  if (start === -1) return null;
  const end = content.lastIndexOf("</svg>");
  if (end === -1 || end < start) return null;
  return content.slice(start, end + "</svg>".length);
}

// <img> does not run scripts inside SVG, so a data URL preview is safe
// without sanitising; SMIL and CSS animation still play.
export const svgDataUrl = (svg) =>
  `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
