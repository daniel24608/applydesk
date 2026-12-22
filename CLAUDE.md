# Working agreement

- After making a change, commit it, push the working branch, open a pull request into `main`, and merge it
  right away (merge commit). No need to ask for confirmation first; the owner has asked for this standing
  auto-merge. Run the test suite (`python -m pytest -q`) before merging, and don't merge if it fails.
- Log every change in `log.md`, newest first under today's date, in the same commit as the change: what changed and why it
  matters, in plain words. Include changes to local data (say what and where the backup is). No personal details.
