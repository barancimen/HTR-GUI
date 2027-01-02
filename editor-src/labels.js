// The illustration labels: "[Illustration: a bicycle]", and the stored form
// "[Illustration: a bicycle | notebook.pdf | p. 12]", where the file name may
// contain pairs of square brackets. htr/textops.py holds the same patterns.

const START = String.raw`\[[ \t]*Illustration[ \t]*:`;
const INSIDE = String.raw`(?:(?!${START})(?:\[[^\[\]\n]*\]|[^\]\n]))`;
const DESCRIPTION = String.raw`(?:(?!${START})(?:\[[^\[\]|\n]*\]|[^\]|\n]))*`;
const PAGE = String.raw`\|[ \t]*p\.[ \t]*\d+[ \t]*\]`;

export const ILLUSTRATION = new RegExp(
  String.raw`${START}(${DESCRIPTION})(?:\|${INSIDE}*?\.\w+[ \t]*${PAGE}|\|(${INSIDE}*)\]|\])`,
  'gi',
);

// Reduces every label to the form without a file name and page number.
export function withoutLabels(text) {
  return text.replace(ILLUSTRATION, (label, description, rest = '') => {
    const parts = `${description}|${rest}`.split('|').map((part) => part.trim()).filter(Boolean);
    return `[Illustration: ${parts.join(' / ') || 'unknown'}]`;
  });
}
