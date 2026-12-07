# Copilot app hook payloads

The shapes the GitHub Copilot app's hooks receive, as the T404 phase-0 probe recorded them
(CP001 §3), with session IDs and texts replaced by sample values and paths by placeholders
the tests fill in (`{worktree}`, `{home}`, `{outside}`, `{prompt}`). The app puts the long-path
prefix before the directory in `cwd`; `preToolUse-batch.json` is the batch shape
(CP001 §3.3 item 5).
