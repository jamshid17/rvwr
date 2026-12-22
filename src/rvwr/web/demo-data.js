'use strict';

// A frozen example of the payload returned by /api/diff. No Git repository or agent is involved.
window.rvwrDemoData = {
  context: { agent: 'Codex', session_title: 'Add a greeting for returning readers', session_id: 'demo-session', repository: 'sample/reading-room' },
  stats: { files_changed: 3, additions: 6, deletions: 2 },
  files: [
    { old_path: 'src/greeting.py', new_path: 'src/greeting.py', status: 'modified',
      gaps: [
        { old: 1, new: 1, lines: ['"""Greetings for the reading room."""', '', ''] },
        { old: 6, new: 7, lines: ['', '', 'def farewell():', '    return "See you next time!"'] },
      ], hunks: [
      { header: '@@ -4,2 +4,3 @@', lines: [
        { type: 'ctx', old_line: 4, new_line: 4, content: 'def greeting(name):' },
        { type: 'del', old_line: 5, content: '    return "Welcome!"' },
        { type: 'add', new_line: 5, content: '    reader = name.strip() or "reader"' },
        { type: 'add', new_line: 6, content: '    return f"Welcome back, {reader}!"' },
      ] },
    ] },
    { old_path: '', new_path: 'tests/test_greeting.py', status: 'added', hunks: [
      { header: '@@ -0,0 +1,4 @@', lines: [
        { type: 'add', new_line: 1, content: 'from src.greeting import greeting' },
        { type: 'add', new_line: 2, content: '' },
        { type: 'add', new_line: 3, content: 'def test_blank_name():' },
        { type: 'add', new_line: 4, content: '    assert greeting(" ") == "Welcome back, reader!"' },
      ] },
    ] },
    { old_path: 'docs/welcome.txt', new_path: '', status: 'deleted', hunks: [
      { header: '@@ -1 +0,0 @@', lines: [
        { type: 'del', old_line: 1, content: 'Welcome!' },
      ] },
    ] },
  ],
};
