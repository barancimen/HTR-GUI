// The smallest edit that turns one text into another.

const isHighSurrogate = (code) => code >= 0xd800 && code <= 0xdbff;
const isLowSurrogate = (code) => code >= 0xdc00 && code <= 0xdfff;

// Keeps the common start and end and replaces what is between them.
function trimmedChange(before, after, offset) {
  const limit = Math.min(before.length, after.length);
  let start = 0;
  while (start < limit && before[start] === after[start]) start++;
  if (start && isHighSurrogate(before.charCodeAt(start - 1))) start--;
  let end = 0;
  while (end < limit - start && before.at(-1 - end) === after.at(-1 - end)) end++;
  if (end && isLowSurrogate(before.charCodeAt(before.length - end))) end--;
  return {
    from: offset + start,
    to: offset + before.length - end,
    insert: after.slice(start, after.length - end),
  };
}

// When both texts have the same number of lines, each changed line gets its own
// edit. The server does this when it completes several illustration labels, and
// a cursor between two of them must stay where it is.
export function minimalChanges(before, after) {
  const oldLines = before.split('\n');
  const newLines = after.split('\n');
  if (oldLines.length !== newLines.length) return [trimmedChange(before, after, 0)];
  const changes = [];
  let offset = 0;
  oldLines.forEach((line, i) => {
    if (line !== newLines[i]) changes.push(trimmedChange(line, newLines[i], offset));
    offset += line.length + 1;
  });
  return changes;
}
