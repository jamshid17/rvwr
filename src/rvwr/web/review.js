'use strict';

const $ = selector => document.querySelector(selector);
const viewer = $('#viewer');
const composer = $('#comment-form');
const selection = window.getSelection();
const demo = location.pathname === '/demo/' || location.protocol === 'file:';
const token = location.hash.slice(1);
const api = (path, options = {}) => fetch(path, {
  ...options,
  headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
});

let files = [], selectedFile = 0, mode = 'unified';
const comments = [], seen = new Set(), expandedGaps = new Set();
let byFile = [], required = 0;
let panes = new Map(), cursor = null, visual = null, caretRow = null;
let mousePane = null, selectionLocation = null, commentLocation = null;
let verdict, withFeedback = false, pending = false, finished = false;
let leader = false, pendingGo = false, rowsBySlot = new Map(), threadSlots = new Map(), fileThreads = new Map();
let cursorRepeatRate = 5; // Maximum keyboard repeat moves per second.
let lastCursorMotionAt = -Infinity;
const alignThreads = new ResizeObserver(entries => {
  for (const { target } of entries) syncThreadHeight(threadSlots.get(Number(target.dataset.slot)));
});

let draftKey, baseRevision = null, dirty = false, saving = null, timer;
let sending = null, recoveredRequest = null, editRevision, draftConflict = false;

function snapshot() {
  const point = cursor?.entry.fileIndex === selectedFile ? cursor : null;
  return {
    revision: editRevision,
    read_lines: [...seen], line_comments: [...comments], summary_comment: $('#summary').value,
    mode, file: selectedFile,
    cursor: point && { id: point.entry.id, side: point.entry.side, column: point.column },
    editor: commentLocation && { location: commentLocation, text: $('#comment-text').value },
  };
}

function changed() {
  if (!draftKey || finished || draftConflict) return;
  if (!dirty) editRevision = crypto.randomUUID().replaceAll('-', '');
  dirty = true;
  $('#draft-status').textContent = 'Saving draft…';
  if (!timer) timer = setTimeout(() => { timer = null; flushDraft().catch(() => {}); }, 180);
}

async function flushDraft() {
  if (!draftKey) return;
  if (draftConflict) throw Error('Reload to use the draft saved in the other tab.');
  if (saving) return saving;
  saving = (async () => {
    while (dirty || sending) {
      // Retry the same revision if the server saved it but its reply was lost.
      if (!sending) {
        sending = snapshot();
        dirty = false;
      }
      const body = JSON.stringify({ key: draftKey, base: baseRevision, in_flight: recoveredRequest, draft: sending });
      const response = await api('/api/draft', { method: 'POST', body,
        keepalive: new Blob([body]).size < 60000 });
      if (!response.ok) {
        draftConflict = response.status === 409;
        if (!draftConflict && response.status < 500) {
          sending = null;
          dirty = true;
        }
        throw Error((await response.json()).error);
      }
      baseRevision = sending.revision;
      recoveredRequest = null;
      sending = null;
    }
    $('#draft-status').textContent = 'Draft saved';
  })();
  try {
    await saving;
  } catch (error) {
    $('#draft-status').textContent = 'Draft unsaved. ' + error.message;
    throw error;
  } finally {
    saving = null;
  }
}

// Keep the last edits across an immediate reload or tab close, even while a
// request is in flight. Only restore them on top of their own server revision.
window.addEventListener('pagehide', () => {
  if (!draftKey || finished || draftConflict || (!dirty && !sending)) return;
  try {
    localStorage.setItem(draftKey, JSON.stringify({ base: baseRevision,
      previous: sending?.revision, draft: dirty ? snapshot() : sending }));
  } catch { /* The server copy remains available when browser storage is full. */ }
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden && draftKey && !finished && (dirty || sending)) flushDraft().catch(() => {});
});

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const filePath = file => file.new_path || file.old_path;
const idFor = (file, hunk, line) => `${file}:${hunk}:${line}`;

function updateCoverage() {
  let read = 0;
  byFile.forEach((ids, index) => {
    const complete = ids.every(id => seen.has(id));
    const check = $('#files').children[index].firstChild;
    check.textContent = complete ? '✓' : '○';
    check.classList.toggle('read', complete);
    if (complete) read++;
  });
  $('#progress').textContent = `${read}/${files.length} files read · ${seen.size}/${required} lines`;
  $('#bar').value = required ? seen.size / required : 1;
  const hasComments = comments.length > 0;
  $('#approve').hidden = hasComments;
  $('#approve').disabled = pending || hasComments || seen.size !== required;
  $('#request').hidden = !hasComments;
  $('#request').disabled = pending || !hasComments;
  $('#request-feedback').disabled = pending;
  $('#cancel').disabled = pending;
  $('#status').textContent = hasComments ? 'Comments are ready to submit with Request changes.'
    : seen.size === required ? 'Every diff line has been visited.' : 'Visit every diff line with the cursor to approve.';
}

function visit(id) {
  if (seen.has(id)) return;
  seen.add(id);
  updateCoverage();
}

function lineLocation(entry) {
  return { file: filePath(files[entry.fileIndex]), line: entry.line, side: entry.side };
}

function addRow(lane, pane, item, slot, fileIndex) {
  if (!item) {
    const blank = el('div', undefined, 'line blank');
    lane.append(blank);
    return blank;
  }
  const { line, id } = item;
  const side = pane === 'unified' ? (line.type === 'del' ? 'old' : 'new') : pane;
  const row = el('div', undefined, 'line ' + line.type);
  row.dataset.lineId = id;
  row.classList.toggle('visited', seen.has(id));
  const gutter = el('div', undefined, 'gutter');
  const code = el('span', undefined, 'code');
  const source = el('div', undefined, 'source');
  const text = document.createTextNode(line.content);
  const entries = panes.get(pane);
  const entry = { pane, slot, index: entries.length, fileIndex, side, line: line[side + '_line'], numbers: line, id, row, code, text };
  entries.push(entry);
  code.append(text);
  source.append(code);
  const button = el('button', '+');
  button.setAttribute('aria-label', `Comment on ${side} line ${entry.line}`);
  button.title = 'Comment on this line (Space then c with the cursor on this line)';
  button.onclick = () => openComment(lineLocation(entry));
  gutter.append(button);
  for (const column of pane === 'unified' ? ['old', 'new'] : [pane]) {
    gutter.append(el('span', line[column + '_line'] ?? '', 'num'));
  }
  const mark = el('span', { add: '+', del: '−', ctx: ' ' }[line.type], 'mark');
  gutter.append(mark);
  row.append(gutter, source);
  lane.append(row);
  code.dataset.pane = pane;
  code.dataset.index = entry.index;
  return row;
}

function splitRows(items) {
  const rows = [];
  let old = [], added = [];
  function flush() {
    for (let i = 0; i < Math.max(old.length, added.length); i++) rows.push([old[i], added[i]]);
    old = [];
    added = [];
  }
  for (const item of items) {
    if (item.line.type === 'del') old.push(item);
    else if (item.line.type === 'add') added.push(item);
    else {
      flush();
      rows.push([item, item]);
    }
  }
  flush();
  return rows;
}

function clearSelection() {
  visual = null;
  mousePane = null;
  selection.removeAllRanges();
  setSelectionLocation(null);
}

function addContextGap(lanes, file, fileIndex, index) {
  const gap = file.gaps?.[index];
  if (!gap?.lines.length) return;
  const key = fileIndex + ':' + index;
  const position = index === 0 ? 'above' : index === file.hunks.length ? 'below' : 'between changes';
  const arrow = { above: '↑', below: '↓', 'between changes': '↕' }[position];
  const count = gap.lines.length;
  const controls = lanes.map(lane => {
    const button = el('button', undefined, 'context-toggle');
    const icon = el('span', arrow);
    icon.setAttribute('aria-hidden', 'true');
    const label = el('span');
    button.append(icon, label);
    const content = el('div');
    content.id = `context-${fileIndex}-${index}-${lane.dataset.pane}`;
    button.setAttribute('aria-controls', content.id);
    button.onclick = () => {
      if (expandedGaps.has(key)) expandedGaps.delete(key);
      else expandedGaps.add(key);
      update();
    };
    lane.append(button, content);
    return { button, label, content, pane: lane.dataset.pane };
  });

  function update() {
    const open = expandedGaps.has(key);
    for (const { button, label, content, pane } of controls) {
      button.setAttribute('aria-expanded', String(open));
      label.textContent = `${open ? 'Hide' : 'Show'} ${count} unchanged line${count === 1 ? '' : 's'} ${position}`;
      content.replaceChildren();
      if (!open) continue;
      const rows = document.createDocumentFragment();
      gap.lines.forEach((text, offset) => {
        const row = el('div', undefined, 'line ctx');
        const gutter = el('div', undefined, 'gutter context-gutter');
        for (const side of pane === 'unified' ? ['old', 'new'] : [pane]) {
          gutter.append(el('span', gap[side] + offset, 'num'));
        }
        gutter.append(el('span', ' ', 'mark'));
        row.append(gutter, el('div', text, 'source'));
        rows.append(row);
      });
      content.append(rows);
    }
  }
  update();
}

function render(previous = null, metadataFile = null) {
  pendingGo = false;
  clearSelection();
  $('#composer-storage').append(composer);
  alignThreads.disconnect();
  threadSlots = new Map();
  rowsBySlot = new Map();
  fileThreads = new Map();
  viewer.replaceChildren();
  viewer.scrollTop = 0;
  panes = new Map();
  cursor = caretRow = null;
  $('#comment-file').disabled = false;
  const paneNames = mode === 'split' ? ['old', 'new'] : ['unified'];
  for (const pane of paneNames) panes.set(pane, []);
  let slot = 0;

  files.forEach((file, fileIndex) => {
    const section = el('section', undefined, 'file-section');
    section.dataset.fileIndex = fileIndex;
    const heading = el('div', undefined, 'stack-file-heading');
    const name = el('strong', filePath(file), 'stack-file-name');
    const status = el('span', file.status, 'stack-file-status');
    heading.append(name, status);
    section.append(heading);
    const threads = el('div', undefined, 'file-threads');
    fileThreads.set(fileIndex, threads);
    section.append(threads);

    if (!file.hunks.length) {
      section.append(el('p', file.binary ? 'Binary file changed.' : 'File metadata changed.', 'empty metadata-cursor'));
      viewer.append(section);
      if (fileIndex === (metadataFile ?? selectedFile)) visit(`${fileIndex}:meta`);
      return;
    }

    const diff = el('div', undefined, 'diff ' + mode);
    const lanes = paneNames.map(pane => {
      const lane = el('div', undefined, 'lane');
      lane.dataset.pane = pane;
      if (mode === 'split') lane.append(el('h3', pane === 'old' ? 'Before' : 'After', 'pane-title'));
      diff.append(lane);
      return lane;
    });
    let digits = 1;
    for (const gap of file.gaps || []) {
      digits = Math.max(digits, String(Math.max(gap.old, gap.new) + gap.lines.length - 1).length);
    }
    file.hunks.forEach((hunk, hi) => {
      addContextGap(lanes, file, fileIndex, hi);
      const items = hunk.lines.map((line, li) => {
        digits = Math.max(digits, String(Math.max(line.old_line ?? 0, line.new_line ?? 0)).length);
        return { line, id: idFor(fileIndex, hi, li) };
      });
      lanes.forEach(lane => {
        const title = el('div', hunk.header, 'hunk-title');
        title.title = hunk.header;
        lane.append(title);
      });
      const rows = mode === 'split' ? splitRows(items) : items.map(item => [item]);
      for (const row of rows) {
        rowsBySlot.set(slot, lanes.map((lane, index) => addRow(lane, paneNames[index], row[index], slot, fileIndex)));
        slot++;
      }
    });
    addContextGap(lanes, file, fileIndex, file.hunks.length);
    diff.style.setProperty('--number-width', `calc(${digits}ch + 10px)`);
    section.append(diff);
    viewer.append(section);
  });

  renderInlineComments();
  viewer.focus({ preventScroll: true });
  const first = paneNames.map(pane => panes.get(pane)[0]).filter(Boolean)
    .sort((a, b) => a.slot - b.slot)[0];
  const targetPane = mode === 'split' ? previous?.entry.side : 'unified';
  const restored = panes.get(targetPane)?.find(entry => entry.id === previous?.entry.id);
  if (metadataFile !== null) jumpToFile(metadataFile);
  else if (restored || first) moveCursor(restored || first, restored ? previous.column : 0, Boolean(restored));
}
function offsetAt(entry, column) {
  // DOM offsets count UTF-16 units. Review coordinates count Unicode code points.
  if (!entry.offsets) {
    entry.offsets = [0];
    for (const char of entry.text.data) entry.offsets.push(entry.offsets.at(-1) + char.length);
  }
  return entry.offsets[Math.min(column, entry.offsets.length - 1)];
}

function length(entry) {
  offsetAt(entry, 0);
  return entry.offsets.length - 1;
}

function revealVertically(node) {
  const bounds = node.getBoundingClientRect();
  const box = viewer.getBoundingClientRect();
  const top = box.top + viewer.clientTop + 8;
  const bottom = box.top + viewer.clientTop + viewer.clientHeight - 8;
  if (bounds.top < top || bounds.height > bottom - top) viewer.scrollTop += bounds.top - top;
  else if (bounds.bottom > bottom) viewer.scrollTop += bounds.bottom - bottom;
}

function revealCaret(caret, entry) {
  revealVertically(entry.row);
  const lane = entry.row.closest('.lane');
  const bounds = lane.getBoundingClientRect();
  const left = bounds.left + lane.clientLeft + entry.row.firstChild.offsetWidth + 4;
  const right = bounds.left + lane.clientLeft + lane.clientWidth - 8;
  const rect = caret.getBoundingClientRect();
  if (rect.left < left) lane.scrollLeft += rect.left - left;
  else if (rect.right > right) lane.scrollLeft += rect.right - right;
}

function jumpToFile(fileIndex) {
  selectedFile = fileIndex;
  updateFileSelection();
  const section = viewer.querySelector(`.file-section[data-file-index="${fileIndex}"]`);
  section?.scrollIntoView({ block: 'start' });
  $('#filename').textContent = filePath(files[fileIndex]);
  $('#file-status').textContent = files[fileIndex].status;
  const entry = [...panes.values()].flat().find(item => item.fileIndex === fileIndex);
  if (entry) {
    viewer.focus({ preventScroll: true });
    moveCursor(entry, 0, false);
  } else {
    cursor = null;
    visit(`${fileIndex}:meta`);
    changed();
  }
}

function updateFileSelection() {
  [...$('#files').children].forEach((button, index) => {
    button.setAttribute('aria-current', index === selectedFile ? 'true' : 'false');
  });
}

function moveCursor(entry, column, reveal = true, goal = column) {
  column = Math.max(0, Math.min(column, length(entry)));
  caretRow?.classList.remove('cursor-row');
  caretRow?.querySelector('.caret')?.remove();
  cursor = { entry, column, goal };
  selectedFile = entry.fileIndex;
  updateFileSelection();
  $('#filename').textContent = filePath(files[selectedFile]);
  $('#file-status').textContent = files[selectedFile].status;
  caretRow = entry.row;
  caretRow.classList.add('cursor-row');
  const range = document.createRange();
  range.setStart(entry.text, offsetAt(entry, column));
  range.collapse(true);
  const caret = el('span', undefined, 'caret');
  caret.setAttribute('aria-hidden', 'true');
  const source = entry.code.parentElement;
  const rect = range.getClientRects()[0];
  caret.style.left = `${(rect?.left ?? entry.code.getBoundingClientRect().left) - source.getBoundingClientRect().left}px`;
  source.append(caret);
  if (reveal) revealCaret(caret, entry);
  for (const row of rowsBySlot.get(entry.slot)) {
    if (row.dataset.lineId === entry.id) row.classList.add('visited');
  }
  visit(entry.id);
  changed();
  if (visual) paintVisualSelection();
}

function moveByWord(key) {
  const { entry, column } = cursor;
  const entries = panes.get(entry.pane);
  const motion = key.toLowerCase();
  const backward = motion === 'b';
  const word = key === motion ? /[\p{L}\p{M}\p{N}_]+|[^\s\p{L}\p{M}\p{N}_]+/gu : /\S+/gu;
  const step = backward ? -1 : 1;
  for (let index = entry.index; entries[index]; index += step) {
    const next = entries[index];
    const matches = [...next.text.data.matchAll(word)];
    const positions = matches.map(match => motion === 'e'
      ? columnAt(next, match.index + match[0].length) - 1
      : columnAt(next, match.index));
    if (!next.text.length) positions.push(0);
    if (backward) positions.reverse();
    const target = positions.find(position => next !== entry || (backward ? position < column : position > column));
    if (target !== undefined) {
      moveCursor(next, target);
      return;
    }
  }
}

function setSelectionLocation(location) {
  selectionLocation = location;
  $('#comment-selection').disabled = !location;
}

function selectRange(start, end) {
  if (start.entry.fileIndex !== end.entry.fileIndex) return null;
  if (start.entry === end.entry && start.column === end.column) return null;
  return {
    ...lineLocation(start.entry),
    range: {
      start_column: start.column,
      end_line: end.entry.line,
      end_side: end.entry.side,
      end_column: end.column,
      view: mode,
    },
  };
}

function paintVisualSelection() {
  const anchor = visual.anchor;
  const forward = anchor.entry.index < cursor.entry.index ||
    (anchor.entry === cursor.entry && anchor.column <= cursor.column);
  const first = forward ? anchor : cursor;
  const last = forward ? cursor : anchor;
  const start = { entry: first.entry, column: visual.lines ? 0 : first.column };
  const end = { entry: last.entry, column: visual.lines ? length(last.entry) : Math.min(last.column + 1, length(last.entry)) };
  const range = document.createRange();
  range.setStart(start.entry.text, offsetAt(start.entry, start.column));
  range.setEnd(end.entry.text, offsetAt(end.entry, end.column));
  selection.removeAllRanges();
  selection.addRange(range);
  setSelectionLocation(selectRange(start, end) || (visual.lines ? lineLocation(start.entry) : null));
}

function entryFor(node) {
  const code = (node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement)?.closest('.code');
  return code ? panes.get(code.dataset.pane)?.[Number(code.dataset.index)] : null;
}

function columnAt(entry, offset) {
  offsetAt(entry, 0);
  const index = entry.offsets.findIndex(value => value >= offset);
  return index < 0 ? length(entry) : index;
}

function readMouseSelection() {
  if (visual) return;
  const from = entryFor(selection.anchorNode);
  const to = entryFor(selection.focusNode);
  if (!selection.rangeCount || selection.isCollapsed || !viewer.contains(selection.anchorNode)) {
    setSelectionLocation(null);
    return;
  }
  const range = selection.getRangeAt(0);
  const pane = mousePane || from?.pane || to?.pane;
  const entries = panes.get(pane);
  if (!entries || (from && to && (from.pane !== to.pane || from.fileIndex !== to.fileIndex))) {
    setSelectionLocation(null);
    return;
  }
  const startEntry = entryFor(range.startContainer) || entries.find(entry => range.intersectsNode(entry.code));
  const endEntry = entryFor(range.endContainer) || entries.findLast(entry => range.intersectsNode(entry.code));
  if (startEntry?.pane !== pane || endEntry?.pane !== pane || startEntry?.fileIndex !== endEntry?.fileIndex) {
    setSelectionLocation(null);
    return;
  }
  const start = { entry: startEntry, column: range.startContainer === startEntry.text ? columnAt(startEntry, range.startOffset) : 0 };
  const end = { entry: endEntry, column: range.endContainer === endEntry.text ? columnAt(endEntry, range.endOffset) : length(endEntry) };
  setSelectionLocation(selectRange(start, end));
}

viewer.addEventListener('pointerdown', event => {
  pendingGo = false;
  if (!event.target.closest('.source')) return;
  clearSelection();
  mousePane = event.target.closest('.lane').dataset.pane;
});
viewer.addEventListener('pointerup', () => {
  const entry = entryFor(selection.focusNode);
  if (entry) moveCursor(entry, columnAt(entry, selection.focusNode === entry.text ? selection.focusOffset : 0), false);
  readMouseSelection();
});
document.addEventListener('selectionchange', readMouseSelection);
$('#comment-selection').addEventListener('mousedown', event => event.preventDefault());
$('#comment-selection').onclick = () => {
  if (selectionLocation) openComment(selectionLocation);
};
$('#comment-file').onclick = () => openComment({ file: filePath(files[selectedFile]) });

function moveByPage(entries, direction, fraction) {
  const { entry, goal } = cursor;
  const top = entry.row.getBoundingClientRect().top;
  const distance = viewer.clientHeight * fraction;
  let index = entry.index;
  while (entries[index + direction]) {
    index += direction;
    if (Math.abs(entries[index].row.getBoundingClientRect().top - top) >= distance) break;
  }
  if (!visual) clearSelection();
  moveCursor(entries[index], goal, true, goal);
  viewer.scrollTop += entries[index].row.getBoundingClientRect().top - top;
}

function allowCursorMotion(event) {
  const now = performance.now();
  if (event.repeat && now - lastCursorMotionAt < 1000 / cursorRepeatRate) return false;
  lastCursorMotionAt = now;
  return true;
}

viewer.addEventListener('blur', () => { pendingGo = false; });
viewer.addEventListener('keydown', event => {
  if (leader || event.target !== viewer || !cursor || event.metaKey || event.altKey || event.isComposing) return;
  const { entry, column, goal } = cursor;
  const entries = panes.get(entry.pane);
  const go = pendingGo;
  pendingGo = false;
  if (event.ctrlKey) {
    if (event.shiftKey || !['d', 'u', 'f', 'b'].includes(event.key)) return;
    event.preventDefault();
    if (!allowCursorMotion(event)) return;
    moveByPage(entries, 'df'.includes(event.key) ? 1 : -1, 'du'.includes(event.key) ? .5 : 1);
    return;
  }
  switch (event.key) {
    case 'PageDown':
    case 'PageUp':
      if (!allowCursorMotion(event)) break;
      moveByPage(entries, event.key === 'PageDown' ? 1 : -1, 1);
      break;
    case 'g':
      if (event.repeat) break;
      if (!go) {
        pendingGo = true;
        break;
      }
      // The second g uses the same motion as Home.
    case 'Home':
    case 'End':
    case 'G': {
      if (!allowCursorMotion(event)) break;
      if (!visual) clearSelection();
      const target = event.key === 'G' || event.key === 'End' ? entries.at(-1) : entries[0];
      moveCursor(target, columnAt(target, target.text.data.search(/\S|$/u)));
      break;
    }
    case 'Escape':
      clearSelection();
      break;
    case 'v':
    case 'V': {
      const lines = event.key === 'V';
      const previous = visual;
      clearSelection();
      if (!previous || previous.lines !== lines) {
        visual = { anchor: previous?.anchor || cursor, lines };
        paintVisualSelection();
      }
      break;
    }
    case 'w':
    case 'e':
    case 'b':
    case 'W':
    case 'E':
    case 'B':
      if (!allowCursorMotion(event)) break;
      if (!visual) clearSelection();
      moveByWord(event.key);
      break;
    case 'h':
    case 'l':
    case 'ArrowLeft':
    case 'ArrowRight':
    case '0':
    case '^':
    case '$': {
      if (!allowCursorMotion(event)) break;
      if (!visual) clearSelection();
      const next = { h: column - 1, ArrowLeft: column - 1, l: column + 1, ArrowRight: column + 1,
        '0': 0, '^': columnAt(entry, entry.text.data.search(/\S|$/u)), '$': length(entry) }[event.key];
      moveCursor(entry, next);
      break;
    }
    case 'j':
    case 'k':
    case 'ArrowDown':
    case 'ArrowUp': {
      if (!allowCursorMotion(event)) break;
      if (!visual) clearSelection();
      const next = entries[entry.index + (['j', 'ArrowDown'].includes(event.key) ? 1 : -1)];
      if (next) moveCursor(next, goal, true, goal);
      break;
    }
    default:
      return;
  }
  event.preventDefault();
});

function switchPane() {
  if (mode !== 'split' || !cursor) return;
  const { entry, column } = cursor;
  const other = panes.get(entry.pane === 'old' ? 'new' : 'old');
  if (!other.length) return;
  const next = other.reduce((best, line) =>
    Math.abs(line.slot - entry.slot) < Math.abs(best.slot - entry.slot) ? line : best);
  clearSelection();
  viewer.focus({ preventScroll: true });
  moveCursor(next, column);
}

document.querySelectorAll('[data-mode]').forEach(button => {
  button.onclick = () => {
    if (mode === button.dataset.mode || !files.length || finished) return;
    mode = button.dataset.mode;
    document.querySelectorAll('[data-mode]').forEach(option => {
      option.setAttribute('aria-pressed', String(option === button));
    });
    $('#pane-shortcut').hidden = mode !== 'split';
    render(cursor);
    changed();
  };
});

function locationLabel(location) {
  if (!location.line) return location.file;
  const start = `${location.file}:${location.line}`;
  if (!location.range) return `${start} (${location.side})`;
  const span = location.range;
  return `${start}:${span.start_column + 1} (${location.side}) → ${span.end_line}:${span.end_column + 1} (${span.end_side})`;
}

function locationEntry(location) {
  const entries = panes.get(mode === 'split' ? location.side : 'unified');
  return entries?.find(entry => filePath(files[entry.fileIndex]) === location.file && entry.numbers[location.side + '_line'] === location.line);
}

function syncThreadHeight(slots) {
  if (!slots) return;
  const height = Math.max(...slots.map(slot => slot.firstChild.getBoundingClientRect().height));
  for (const slot of slots) slot.style.minHeight = height + 'px';
}

function threadFor(location) {
  if (!location.line) return fileThreads.get(files.findIndex(file => filePath(file) === location.file));
  const entry = locationEntry(location);
  if (!entry) return null;
  if (!threadSlots.has(entry.slot)) {
    const slots = rowsBySlot.get(entry.slot).map(row => {
      const slot = el('div', undefined, 'thread-slot');
      const content = el('div', undefined, 'thread-content');
      slot.append(content);
      row.before(slot);
      if (mode === 'split') {
        content.dataset.slot = entry.slot;
        alignThreads.observe(content);
      }
      return slot;
    });
    threadSlots.set(entry.slot, slots);
  }
  return threadSlots.get(entry.slot)[entry.pane === 'new' ? 1 : 0].firstChild;
}

function renderInlineComments() {
  $('#composer-storage').append(composer);
  alignThreads.disconnect();
  for (const slots of threadSlots.values()) for (const slot of slots) slot.remove();
  threadSlots.clear();
  for (const threads of fileThreads.values()) threads.replaceChildren();
  comments.forEach((comment, index) => threadFor(comment)?.append(commentCard(comment, index, true)));
  if (commentLocation) threadFor(commentLocation)?.append(composer);
  if (mode === 'split') for (const slots of threadSlots.values()) syncThreadHeight(slots);
}

function openComment(location) {
  const sameTarget = commentLocation && locationLabel(commentLocation) === locationLabel(location);
  commentLocation = location;
  $('#comment-location').textContent = locationLabel(location);
  if (!sameTarget) $('#comment-text').value = '';
  renderInlineComments();
  revealVertically(composer);
  $('#comment-text').focus({ preventScroll: true });
  changed();
}

function closeComposer() {
  changed();
  commentLocation = null;
  renderInlineComments();
  viewer.focus({ preventScroll: true });
}

$('#summary').oninput = changed;
$('#comment-text').oninput = changed;
$('#dismiss-comment').onclick = closeComposer;
composer.onsubmit = event => {
  event.preventDefault();
  const comment = $('#comment-text').value.trim();
  if (!comment) return;
  comments.push({ ...commentLocation, comment });
  changed();
  commentLocation = null;
  clearSelection();
  renderComments();
  viewer.focus({ preventScroll: true });
};

function jumpToComment(comment, index) {
  const file = files.findIndex(file => filePath(file) === comment.file);
  if (file < 0) return;
  jumpToFile(file);
  const card = viewer.querySelector('[data-comment-index="' + index + '"]');
  if (card) {
    revealVertically(card);
    card.focus({ preventScroll: true });
  }
}

function commentCard(comment, index, inline) {
  const card = el('article', undefined, 'comment');
  const label = locationLabel(comment);
  const title = el(inline ? 'div' : 'button', label, inline ? 'location muted' : 'location comment-link');
  if (!inline) {
    title.title = 'Jump to comment in diff (Enter)';
    title.onclick = () => jumpToComment(comment, index);
  } else {
    card.dataset.commentIndex = index;
    card.tabIndex = -1;
  }
  const remove = el('button', 'Remove');
  remove.className = 'remove-comment';
  remove.title = 'Remove this comment (Space then x when focused)';
  remove.onclick = () => {
    comments.splice(index, 1);
    changed();
    renderComments();
    viewer.focus({ preventScroll: true });
  };
  card.append(title, el('p', comment.comment), remove);
  return card;
}

function renderComments() {
  const panel = $('#comments');
  panel.replaceChildren();
  $('#comment-count').textContent = comments.length;
  if (!comments.length) panel.append(el('p', 'No comments yet.', 'muted'));
  comments.forEach((comment, index) => panel.append(commentCard(comment, index, false)));
  renderInlineComments();
  updateCoverage();
}

for (const [id, value, title] of [
  ['approve', 'approved', 'Approve changes'],
  ['request', 'changes_requested', 'Request changes'],
  ['request-feedback', 'changes_requested', 'Request changes with feedback'],
  ['cancel', 'cancelled', 'Cancel review'],
]) {
  $('#' + id).onclick = () => {
    verdict = value;
    withFeedback = id === 'request-feedback';
    $('#dialog-title').textContent = title;
    $('#summary-field').hidden = !withFeedback;
    $('#error').textContent = '';
    $('#review-dialog').showModal();
    if (withFeedback) $('#summary').focus();
    else requestAnimationFrame(() => $('#submit').focus());
  };
}

$('#submit').onclick = async () => {
  if (pending) return;
  const summary = withFeedback ? $('#summary').value.trim() : '';
  if (withFeedback && !summary) {
    $('#error').textContent = 'Enter feedback before submitting.';
    $('#summary').focus();
    return;
  }
  pending = $('#submit').disabled = true;
  updateCoverage();
  try {
    if (demo) {
      const label = { approved: 'Approved', changes_requested: 'Changes requested', cancelled: 'Cancelled' }[verdict];
      $('#demo-outcome').textContent = `${label} · Demo stays open.`;
      $('#review-dialog').close();
      viewer.focus();
      return;
    }
    await flushDraft();
    const response = await api('/api/finalize', {
      method: 'POST',
      body: JSON.stringify({
        verdict, draft_revision: draftKey ? baseRevision : undefined,
        summary_comment: summary,
        line_comments: comments,
        read_lines: [...seen],
      }),
    });
    if (!response.ok) throw Error(await response.text());
    finished = true;
    clearTimeout(timer);
    try { localStorage.removeItem(draftKey); } catch { /* Storage is optional. */ }
    $('#review-dialog').close();
    $('#workspace').replaceChildren(el('p', 'Review submitted. You may close this tab.', 'empty'));
    $('#actions').remove();
  } catch (error) {
    $('#error').textContent = error.message;
  } finally {
    pending = $('#submit').disabled = false;
    if (!finished) updateCoverage();
  }
};

function setLeader(active) {
  leader = active;
  $('#leader-key').classList.toggle('armed', active);
}

document.addEventListener('pointerdown', () => setLeader(false));
window.addEventListener('blur', () => setLeader(false));
document.addEventListener('keydown', event => {
  if (finished || event.defaultPrevented || event.isComposing) return;
  const reviewOpen = $('#review-dialog').open;
  const editingComment = composer.contains(event.target);
  if (reviewOpen || editingComment) {
    if (event.key === 'Enter' && !event.shiftKey &&
        (event.ctrlKey || event.metaKey || event.target.id === 'comment-text')) {
      event.preventDefault();
      if (reviewOpen) $('#submit').click();
      else composer.requestSubmit();
    } else if (editingComment && event.key === 'Escape') {
      event.preventDefault();
      closeComposer();
    }
    return;
  }
  if (!files.length || event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key === ' ') {
    event.preventDefault();
    if (!event.repeat) setLeader(true);
    return;
  }
  if (!leader || event.key === 'Shift') return;
  setLeader(false);
  const actions = {
    u: '[data-mode="unified"]', d: '[data-mode="split"]', f: '#comment-file',
    a: '#approve', r: '#request', R: '#request-feedback', q: '#cancel',
  };
  if (Object.hasOwn(actions, event.key)) {
    event.preventDefault();
    $(actions[event.key]).click();
  } else if (event.key === 'c' && (selectionLocation || cursor)) {
    event.preventDefault();
    openComment(selectionLocation || lineLocation(cursor.entry));
  } else if (event.key === 's') {
    event.preventDefault();
    switchPane();
  } else if (event.key === 'x' && event.target.matches('.remove-comment')) {
    event.preventDefault();
    event.target.click();
  } else if (event.key === '[' || event.key === ']') {
    event.preventDefault();
    const index = selectedFile + (event.key === '[' ? -1 : 1);
    $('#files').children[index]?.click();
  }
});

async function reviewData() {
  if (demo) {
    await new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.onload = resolve;
      script.onerror = () => reject(Error('Could not open demo-data.js.'));
      script.src = './demo-data.js';
      document.head.append(script);
    });
    return window.rvwrDemoData;
  }
  const response = await api('/api/diff');
  if (!response.ok) throw Error(await response.text());
  return response.json();
}

async function load() {
  try {
    const data = await reviewData();
    const { agent, session_title: title, session_id: id, repository } = data.context || {};
    if (agent) {
      const project = repository?.split('/').filter(Boolean).pop() || repository;
      $('#request-agent').textContent = agent;
      $('#request-title').textContent = title || '';
      $('#request-title').title = title || '';
      const detail = $('#request-detail');
      const details = [project, id && `Session ${id}`].filter(Boolean);
      detail.replaceChildren(document.createTextNode(details.join(' · ')));
      detail.title = [repository, id].filter(Boolean).join(' · ');
      const sessionCommand = id && (agent === 'OpenCode' ? `opencode -s ${id}` : agent === 'Codex' ? `codex resume ${id}` : null);
      if (sessionCommand) {
        const copy = el('button', undefined, 'copy-session-command');
        copy.type = 'button';
        copy.setAttribute('aria-label', 'Copy session command');
        copy.title = 'Copy ' + sessionCommand;
        copy.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="5" y="5" width="9" height="10" rx="1.5"></rect><path d="M11 3V2.5A1.5 1.5 0 0 0 9.5 1h-7A1.5 1.5 0 0 0 1 2.5v8A1.5 1.5 0 0 0 2.5 12H3"></path></svg>';
        copy.onclick = async () => {
          await navigator.clipboard.writeText(sessionCommand);
          copy.setAttribute('aria-label', 'Copied session command');
          copy.title = 'Copied';
          setTimeout(() => {
            copy.setAttribute('aria-label', 'Copy session command');
            copy.title = 'Copy ' + sessionCommand;
          }, 1400);
        };
        detail.append(' ', copy);
      }
      $('#request-context').hidden = false;
      document.title = [title || project, agent, 'rvwr'].filter(Boolean).join(' · ');
    }
    files = data.files;
    const { additions, deletions } = data.stats;
    $('#stats').textContent = `${files.length} changed · +${additions} −${deletions}`;
    byFile = files.map((file, fi) => {
      const button = el('button', undefined, 'file');
      button.title = filePath(file) + ' · Space then [ previous file or ] next file';
      const check = el('span', '', 'file-check');
      check.setAttribute('aria-hidden', 'true');
      button.append(check, el('span', filePath(file), 'file-name'));
      button.onclick = () => {
        jumpToFile(fi);
      };
      $('#files').append(button);
      if (!file.hunks.length) return [`${fi}:meta`];
      const ids = [];
      file.hunks.forEach((hunk, hi) => hunk.lines.forEach((_, li) => {
        ids.push(`${fi}:${hi}:${li}`);
      }));
      return ids;
    });
    required = byFile.reduce((total, ids) => total + ids.length, 0);
    const key = data.draft_key;
    let draft = data.draft || { revision: null };
    baseRevision = draft.revision;
    try {
      const backup = key && JSON.parse(localStorage.getItem(key));
      if (backup && (backup.base === baseRevision || backup.previous === baseRevision)) {
        draft = backup.draft;
        recoveredRequest = backup.previous;
      }
      if (key) localStorage.removeItem(key);
    } catch { /* Restore the server copy when browser storage is unavailable. */ }
    if (draft.revision) {
      comments.push(...draft.line_comments);
      for (const id of draft.read_lines) seen.add(id);
      mode = draft.mode;
      selectedFile = draft.file;
      $('#summary').value = draft.summary_comment;
      document.querySelectorAll('[data-mode]').forEach(button =>
        button.setAttribute('aria-pressed', String(mode === button.dataset.mode)));
      $('#pane-shortcut').hidden = mode !== 'split';
      if (draft.editor) {
        commentLocation = draft.editor.location;
        $('#comment-location').textContent = locationLabel(commentLocation);
        $('#comment-text').value = draft.editor.text;
      }
    }
    if (files.length) {
      const point = draft.cursor && { entry: draft.cursor, column: draft.cursor.column };
      render(point, draft.revision && !files[selectedFile].hunks.length ? selectedFile : null);
      renderComments();
    } else viewer.append(el('p', 'No changes.', 'empty'));
    if (demo) {
      $('#demo-read').onclick = () => {
        byFile.forEach(ids => ids.forEach(id => seen.add(id)));
        viewer.querySelectorAll('[data-line-id]').forEach(row => row.classList.add('visited'));
        updateCoverage();
      };
      $('#demo-reset').onclick = () => location.reload();
      $('#demo-tools').hidden = false;
    }
    draftKey = key;
    if (!baseRevision || draft.revision !== baseRevision) {
      changed();
      if (draft.revision) editRevision = draft.revision;
    }
    else $('#draft-status').textContent = 'Draft saved';
    $('#cancel').disabled = false;
    updateCoverage();
  } catch (error) {
    viewer.replaceChildren(el('p', 'Could not load review. ' + error.message, 'empty'));
  }
}

load();
