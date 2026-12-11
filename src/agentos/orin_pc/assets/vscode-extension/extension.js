'use strict';

const vscode = require('vscode');
const fs = require('fs');
const path = require('path');
const os = require('os');

const DEBOUNCE_MS = 300;
const MAX_SELECTION_CHARS = 8000;
const MAX_VISIBLE_CHARS = 16000;
const MAX_DIAGNOSTICS = 50;

const SEVERITY_MAP = {
  0: 'error',
  1: 'warning',
  2: 'info',
  3: 'hint',
};

let pendingTimer = null;

function stateFilePath() {
  return path.join(os.homedir(), '.orin-pc', 'state', 'vscode.json');
}

function collectState() {
  const editor = vscode.window.activeTextEditor;
  const now = new Date().toISOString();
  if (!editor || !editor.document) {
    return {
      updated_at: now,
      file: null,
      language: null,
      dirty: false,
      cursor: null,
      selection: '',
      visible_text: '',
      diagnostics: [],
    };
  }

  const doc = editor.document;
  const filePath = doc.uri.scheme === 'file' ? doc.uri.fsPath : doc.uri.toString();
  const activePos = editor.selection ? editor.selection.active : new vscode.Position(0, 0);

  let selectionText = '';
  if (editor.selection && !editor.selection.isEmpty) {
    selectionText = doc.getText(editor.selection).slice(0, MAX_SELECTION_CHARS);
  }

  const visibleParts = [];
  let visibleLen = 0;
  for (const range of editor.visibleRanges || []) {
    if (visibleLen >= MAX_VISIBLE_CHARS) {
      break;
    }
    const chunk = doc.getText(range);
    const remaining = MAX_VISIBLE_CHARS - visibleLen;
    visibleParts.push(chunk.slice(0, remaining));
    visibleLen += Math.min(chunk.length, remaining);
  }
  const visibleText = visibleParts.join('\n...\n').slice(0, MAX_VISIBLE_CHARS);

  const rawDiagnostics = vscode.languages.getDiagnostics(doc.uri) || [];
  const sortedDiagnostics = rawDiagnostics.slice().sort((a, b) => {
    const sa = typeof a.severity === 'number' ? a.severity : 99;
    const sb = typeof b.severity === 'number' ? b.severity : 99;
    if (sa !== sb) {
      return sa - sb;
    }
    return a.range.start.line - b.range.start.line;
  });

  const diagnostics = sortedDiagnostics.slice(0, MAX_DIAGNOSTICS).map((d) => ({
    severity: SEVERITY_MAP[d.severity] || 'info',
    line: d.range.start.line + 1,
    message: String(d.message || ''),
    source: d.source ? String(d.source) : '',
  }));

  return {
    updated_at: now,
    file: filePath,
    language: doc.languageId || '',
    dirty: Boolean(doc.isDirty),
    cursor: {
      line: activePos.line + 1,
      column: activePos.character + 1,
    },
    selection: selectionText,
    visible_text: visibleText,
    diagnostics,
  };
}

function writeStateAtomic() {
  try {
    const target = stateFilePath();
    const stateDir = path.dirname(target);
    const baseDir = path.dirname(stateDir);
    fs.mkdirSync(baseDir, { recursive: true, mode: 0o700 });
    fs.mkdirSync(stateDir, { recursive: true, mode: 0o700 });

    const payload = JSON.stringify(collectState());
    const tmp = `${target}.tmp.${process.pid}.${Date.now()}`;
    fs.writeFileSync(tmp, payload, { encoding: 'utf8', mode: 0o600 });
    fs.renameSync(tmp, target);
  } catch (_err) {
    // Observer extension must never disrupt the VS Code host.
  }
}

function scheduleWrite() {
  if (pendingTimer) {
    clearTimeout(pendingTimer);
  }
  pendingTimer = setTimeout(() => {
    pendingTimer = null;
    writeStateAtomic();
  }, DEBOUNCE_MS);
}

function activate(context) {
  context.subscriptions.push(
    vscode.window.onDidChangeActiveTextEditor(scheduleWrite),
    vscode.window.onDidChangeTextEditorSelection(scheduleWrite),
    vscode.window.onDidChangeTextEditorVisibleRanges(scheduleWrite),
    vscode.workspace.onDidChangeTextDocument(scheduleWrite),
    vscode.workspace.onDidSaveTextDocument(scheduleWrite),
    vscode.languages.onDidChangeDiagnostics(scheduleWrite)
  );
  scheduleWrite();
}

function deactivate() {
  if (pendingTimer) {
    clearTimeout(pendingTimer);
    pendingTimer = null;
  }
  try {
    const target = stateFilePath();
    if (fs.existsSync(target)) {
      fs.unlinkSync(target);
    }
  } catch (_err) {
    // Observer extension must never disrupt VS Code shutdown.
  }
}

module.exports = {
  activate,
  deactivate,
};
