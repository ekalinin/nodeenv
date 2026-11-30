# Utilities

## Merge an existing Node environment into a Python venv (Windows)

The goal is simply to add an existing Node installation to an existing
Python environment, so activating Python also selects the project's Node.
`integrate_nodeenv.py` does this for projects that already have a standalone
Node environment in `env` and a Python virtual environment in `.venv`.

**For a new setup, using `nodeenv -p` is strongly recommended.** Create and
activate the Python venv first, then let nodeenv install Node into it:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
nodeenv -p
```

Use the migration utility below when reusing an already installed Node/npm.

From your project's directory, run the utility from this checkout:

```powershell
.\.venv\Scripts\python.exe C:\src\nodeenv\utils\integrate_nodeenv.py --dry-run
.\.venv\Scripts\python.exe C:\src\nodeenv\utils\integrate_nodeenv.py
```

Use `--source PATH` and `--venv PATH` for different directory names. Defaults
are relative to the working directory, so the utility can stay in `utils`.

- Missing files and directories are moved without overwriting existing ones.
  If a move fails, the utility rolls back completed moves and reports any
  entries it could not restore.
- The destination must have all four standard Python venv activation scripts.
  The utility checks them before moving files, including during a dry run.
- Absolute symlinks or junctions pointing inside the source environment are
  rejected before any files move, including links in nested directories.
  Recreate these links with relative targets before retrying the migration.
- Existing destination entries are kept and their source copies are listed
  as skipped. Review those copies before removing `env`.
- The utility runs this checkout's `nodeenv -p` with the installed Node
  version to set up activation and deactivation for CMD, PowerShell and
  Git Bash. Existing script line endings are preserved. In Git Bash, use
  `deactivate` to leave both environments. If activation fails, the moved
  files stay in `.venv` so you can fix the error and retry.
- The utility suggests removing `env` only if no entries were skipped and
  activation succeeded.

Requires Windows, Python 3.10+, and source/target directories on the same
filesystem. The Python venv must already exist. Editing a signed
`Activate.ps1` invalidates its original signature. The utility leaves
PowerShell's execution policy unchanged.
