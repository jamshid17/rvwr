#!/bin/sh
# Invoke after the agent finishes editing, before allowing another request.
# Do not use as a post-commit gate: that runs after the commit has happened.
exec rvwr --repo "${1:-.}"
