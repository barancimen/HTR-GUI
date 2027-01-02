// The text editor of the page view: CodeMirror 6 for Markdown, with the marks
// for uncertain readings highlighted and reachable one by one.
// Built into static/vendor/editor.js with "npm run build:editor".

import { Annotation, Compartment, EditorSelection, EditorState, Prec, Transaction } from '@codemirror/state';
import { EditorView, keymap } from '@codemirror/view';
import { defaultKeymap, history, historyKeymap, indentWithTab, isolateHistory } from '@codemirror/commands';
import { search, searchKeymap } from '@codemirror/search';
import { LanguageSupport, indentUnit, syntaxHighlighting } from '@codemirror/language';
import { commonmarkLanguage } from '@codemirror/lang-markdown';
import { classHighlighter } from '@lezer/highlight';
import { compilePattern, findMatches, highlightMatches, unwrapMatch } from './marks.js';
import { continueList, hangingIndent } from './lists.js';
import { minimalChanges } from './changes.js';
import { ILLUSTRATION } from './labels.js';

export { withoutLabels } from './labels.js';

// Marks a change made by setValue, which must not reach onChange.
const fromOutside = Annotation.define();

export function createEditor({ parent, doc = '', uncertainRegex = '', onChange, onSave } = {}) {
  let pattern = compilePattern(uncertainRegex);
  const uncertainMarks = new Compartment();
  const undoHistory = new Compartment();
  const readOnly = new Compartment();

  const uncertainHighlight = () => (pattern ? highlightMatches(pattern, 'cm-uncertain') : []);
  const matches = () => findMatches(view.state.doc, pattern);

  function select(match) {
    if (!match) return false;
    view.dispatch({
      selection: EditorSelection.single(match.from, match.to),
      effects: EditorView.scrollIntoView(
        EditorSelection.range(match.from, match.to), { y: 'center' }),
      userEvent: 'select',
    });
    // Without focus the browser does not show the selection.
    view.focus();
    return true;
  }

  // Accepting is always followed by going to the next mark. This is true in
  // between when the accepted mark has to stay selected.
  let stay = false;

  function nextUncertain() {
    if (stay) {
      stay = false;
      return true;
    }
    const all = matches();
    const { to } = view.state.selection.main;
    return select(all.find((match) => match.from >= to) ?? all[0]);
  }

  function prevUncertain() {
    const all = matches();
    const { from } = view.state.selection.main;
    return select(all.findLast((match) => match.to <= from) ?? all.at(-1));
  }

  function acceptUncertain() {
    if (view.state.readOnly) return false;
    const { from, to } = view.state.selection.main;
    // Two marks can touch each other, so take the one the selection covers most.
    let best = null;
    let bestOverlap = -1;
    for (const match of matches()) {
      const overlap = Math.min(match.to, to) - Math.max(match.from, from);
      if (overlap > bestOverlap) [best, bestOverlap] = [match, overlap];
    }
    const text = best && unwrapMatch(best);
    if (text == null) return false;
    if (text === '') {
      // Only the mark says that a word is missing here, so it stays and is
      // selected for the word to be typed. Once it is selected, there is
      // nothing left to do.
      if (from === best.from && to === best.to) return false;
      stay = true;
      queueMicrotask(() => { stay = false; });
      return select(best);
    }
    view.dispatch({
      changes: { from: best.from, to: best.to, insert: text },
      selection: EditorSelection.cursor(best.from + text.length),
      annotations: isolateHistory.of('full'),
      scrollIntoView: true,
      userEvent: 'input.accept',
    });
    view.focus();
    return true;
  }

  // lineNumber counts from 1. Numbers outside the text go to its nearest line.
  function gotoLine(lineNumber) {
    const { doc } = view.state;
    const number = Math.min(Math.max(Math.trunc(lineNumber) || 1, 1), doc.lines);
    const { from } = doc.line(number);
    view.dispatch({
      selection: EditorSelection.cursor(from),
      effects: EditorView.scrollIntoView(from, { y: 'center' }),
      userEvent: 'select',
    });
    view.focus();
  }

  // These keys are always handled, so that Alt+Arrow never moves a line.
  const markKeys = [
    { key: 'Alt-ArrowDown', run: () => (nextUncertain(), true) },
    { key: 'Alt-ArrowUp', run: () => (prevUncertain(), true) },
    { key: 'Alt-Enter', run: () => (acceptUncertain(), nextUncertain(), true) },
    { key: 'Mod-s', preventDefault: true, run: () => (onSave?.(), true) },
  ];

  const view = new EditorView({
    parent,
    state: EditorState.create({
      doc,
      extensions: [
        Prec.highest(keymap.of(markKeys)),
        keymap.of([
          { key: 'Enter', run: continueList },
          indentWithTab,
          ...searchKeymap,
          ...historyKeymap,
          ...defaultKeymap,
        ]),
        undoHistory.of(history()),
        readOnly.of([]),
        search(),
        new LanguageSupport(commonmarkLanguage),
        // Only adds class names such as tok-heading, without any styles.
        syntaxHighlighting(classHighlighter),
        indentUnit.of('    '),
        EditorState.tabSize.of(4),
        EditorView.lineWrapping,
        hangingIndent,
        uncertainMarks.of(uncertainHighlight()),
        highlightMatches(ILLUSTRATION, 'cm-illustration'),
        EditorView.contentAttributes.of({
          spellcheck: 'false',
          autocorrect: 'off',
          autocapitalize: 'off',
          'aria-label': 'Transcription',
        }),
        EditorView.updateListener.of((update) => {
          const byUser = update.transactions.some(
            (tr) => tr.docChanged && !tr.annotation(fromOutside));
          if (byUser) onChange?.(update.state.doc.toString());
        }),
      ],
    }),
  });

  function setValue(text, { keepSelection = false } = {}) {
    const current = view.state.doc.toString();
    const next = String(text ?? '').replace(/\r\n?/g, '\n');
    if (keepSelection) {
      if (next === current) return;
      view.dispatch({
        changes: minimalChanges(current, next),
        annotations: [fromOutside.of(true), Transaction.addToHistory.of(false)],
      });
      return;
    }
    // Taking the history out and putting it back empties it, while an open
    // search panel stays open.
    view.dispatch({
      changes: { from: 0, to: current.length, insert: next },
      selection: EditorSelection.cursor(0),
      effects: [undoHistory.reconfigure([]), EditorView.scrollIntoView(0, { y: 'start', yMargin: 50 })],
      annotations: fromOutside.of(true),
    });
    view.dispatch({ effects: undoHistory.reconfigure(history()) });
  }

  return {
    getValue: () => view.state.doc.toString(),
    setValue,
    setUncertainRegex(source) {
      pattern = compilePattern(source);
      view.dispatch({ effects: uncertainMarks.reconfigure(uncertainHighlight()) });
    },
    uncertainCount: () => matches().length,
    nextUncertain,
    prevUncertain,
    acceptUncertain,
    gotoLine,
    setReadOnly(value) {
      view.dispatch({
        effects: readOnly.reconfigure(value ? EditorState.readOnly.of(true) : []),
      });
    },
    focus: () => view.focus(),
    destroy: () => view.destroy(),
  };
}
