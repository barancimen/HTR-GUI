// Finding, highlighting and unwrapping the marks in the text.

import { Decoration, MatchDecorator, ViewPlugin } from '@codemirror/view';

// A pattern such as "x*" can match nothing at all. CodeMirror would loop
// forever on an empty match, so this skips them.
class NonEmptyRegExp extends RegExp {
  exec(text) {
    let match = super.exec(text);
    while (match && match[0] === '') {
      this.lastIndex += text.codePointAt(match.index) > 0xffff ? 2 : 1;
      match = super.exec(text);
    }
    return match;
  }
}

// Returns null when the pattern is empty or invalid.
export function compilePattern(source) {
  if (!source) return null;
  for (const flags of ['gu', 'g']) {
    try {
      return new NonEmptyRegExp(source, flags);
    } catch {
      // Try the next set of flags.
    }
  }
  return null;
}

// Searches line by line, as MatchDecorator does, so that the count and the
// highlighting always agree.
export function findMatches(doc, pattern) {
  const found = [];
  if (!pattern) return found;
  let start = 0;
  for (const line of doc.iterLines()) {
    pattern.lastIndex = 0;
    let match;
    while ((match = pattern.exec(line))) {
      const from = start + match.index;
      found.push({ from, to: from + match[0].length, text: match[0], group: match[1] });
    }
    start += line.length + 1;
  }
  return found;
}

// "{?abc?}" gives "abc" and "{??}" gives "". A custom pattern with other signs
// gives its first group. Without a group the text to keep is unknown: null.
export function unwrapMatch({ text, group }) {
  const inner = /^\{\?(.*)\?\}$/s.exec(text);
  return inner ? inner[1] : group ?? null;
}

export function highlightMatches(regexp, className) {
  const decorator = new MatchDecorator({
    regexp,
    decoration: Decoration.mark({ class: className }),
  });
  return ViewPlugin.define(
    (view) => ({
      decorations: decorator.createDeco(view),
      update(update) {
        this.decorations = decorator.updateDeco(update, this.decorations);
      },
    }),
    { decorations: (plugin) => plugin.decorations },
  );
}
