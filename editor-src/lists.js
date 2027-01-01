// List editing that depends only on the text of the line. The Markdown parser
// reads a bullet that is indented too far as code, which happens in notes.

import { EditorSelection, RangeSetBuilder } from '@codemirror/state';
import { Decoration, ViewPlugin } from '@codemirror/view';
import { indentLess } from '@codemirror/commands';

const LIST_ITEM = /^(\s*)(?:([-*+])|(\d{1,9})([.)]))(\s+)/;

// Enter in a list item starts the next item. In an empty item it moves the
// item one level out, and at the outermost level it ends the list.
export function continueList(view) {
  const { state } = view;
  const { main, ranges } = state.selection;
  if (state.readOnly || ranges.length > 1) return false;
  const line = state.doc.lineAt(main.from);
  const item = LIST_ITEM.exec(line.text);
  if (!item || main.from < line.from + item[0].length) return false;

  if (main.empty && item[0].length === line.text.length) {
    if (item[1]) return indentLess(view);
    view.dispatch({
      changes: { from: line.from, to: line.to },
      userEvent: 'delete',
    });
    return true;
  }

  const [, indent, bullet, number, delimiter, space] = item;
  const marker = bullet ?? `${Number(number) + 1}${delimiter}`;
  const insert = `\n${indent}${marker}${space}`;
  // Spaces after the cursor would otherwise double the space after the bullet.
  const endLine = state.doc.lineAt(main.to);
  const rest = endLine.text.slice(main.to - endLine.from);
  const to = main.to + rest.length - rest.trimStart().length;
  view.dispatch({
    changes: { from: main.from, to, insert },
    selection: EditorSelection.cursor(main.from + insert.length),
    scrollIntoView: true,
    userEvent: 'input',
  });
  return true;
}

// Wrapped lines of a list item line up with its text. The width of the indent
// and bullet is measured in the editor's own font, so any font works.
export const hangingIndent = ViewPlugin.fromClass(
  class {
    constructor(view) {
      this.context = document.createElement('canvas').getContext('2d');
      this.readFont(view);
      this.decorations = this.build(view);
    }

    update(update) {
      const fontChanged = update.geometryChanged && this.readFont(update.view);
      if (fontChanged || update.docChanged || update.viewportChanged) {
        this.decorations = this.build(update.view);
      }
    }

    readFont(view) {
      const { font } = getComputedStyle(view.contentDOM);
      if (font === this.font) return false;
      this.font = font;
      this.context.font = font;
      this.byWidth = new Map();
      return true;
    }

    decorationFor(prefix) {
      const text = prefix.replaceAll('\t', '    ');
      let decoration = this.byWidth.get(text);
      if (!decoration) {
        const width = this.context.measureText(text).width.toFixed(2);
        decoration = Decoration.line({
          attributes: { style: `margin-left: ${width}px; text-indent: -${width}px` },
        });
        this.byWidth.set(text, decoration);
      }
      return decoration;
    }

    build(view) {
      const builder = new RangeSetBuilder();
      if (!this.font) return builder.finish();
      for (const { from, to } of view.visibleRanges) {
        for (let pos = from; pos <= to; ) {
          const line = view.state.doc.lineAt(pos);
          const item = LIST_ITEM.exec(line.text);
          if (item) builder.add(line.from, line.from, this.decorationFor(item[0]));
          pos = line.to + 1;
        }
      }
      return builder.finish();
    }
  },
  { decorations: (plugin) => plugin.decorations },
);
