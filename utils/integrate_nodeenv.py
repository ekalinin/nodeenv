r"""Move a standalone Node environment into a Windows Python venv.

Run from the project directory. The defaults are env and .venv, relative to
that directory. Use --dry-run to preview moves and destination collisions.

Move missing files and directories without overwriting destination entries.
If a move fails, restore completed moves. On success, reuse the installed
Node version and let nodeenv -p add its standard activation scripts.
Review any source entries listed as skipped before removing the source.
"""

import argparse
import os
import re
import stat
import subprocess
import sys
from pathlib import Path


BASH_DEACTIVATE = re.compile(
    rb'(?m)^deactivate[ \t]*\(\)[ \t]*\{[ \t]*(\r?\n)')
PYTHON_ACTIVATION = {
    'activate': (
        BASH_DEACTIVATE,
        rb'(?m)^[ \t]*(?:export[ \t]+)?VIRTUAL_ENV=.',
    ),
    'activate.bat': (
        rb'(?im)^[ \t]*set[ \t]+"?VIRTUAL_ENV=.',
        rb'(?im)^[ \t]*set[ \t]+"?PATH=%VIRTUAL_ENV%\\Scripts;',
    ),
    'deactivate.bat': (
        rb'(?im)^[ \t]*set[ \t]+"?VIRTUAL_ENV="?\r?$',
        rb'(?im)^[ \t]*set[ \t]+"?PATH=%_OLD_VIRTUAL_PATH%',
    ),
    'Activate.ps1': (
        rb'(?im)^function[ \t]+global:deactivate\b',
        rb'(?im)^\$env:VIRTUAL_ENV[ \t]*=[ \t]*\$VenvDir\b',
    ),
}
BASH_NODE_TEARDOWN = (
    b'    if declare -F deactivate_node >/dev/null; then\n'
    b'        deactivate_node "$@"\n'
    b'    fi\n'
)


def is_link(path):
    # Path.is_junction() is unavailable on Python 3.10 and 3.11.
    attributes = getattr(path.lstat(), 'st_file_attributes', 0)
    return path.is_symlink() or bool(
        attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def is_directory(path):
    return path.is_dir() and not is_link(path)


def normalize_link_path(path):
    path = os.fspath(path)
    # Junction targets use Windows extended-length path syntax.
    if path.startswith('\\\\?\\'):
        path = path[4:]
        if path.startswith('UNC\\'):
            path = '\\\\' + path[4:]
    return Path(os.path.normpath(path))


def validate_move_links(path, source):
    source = normalize_link_path(source)
    pending = [path]
    while pending:
        entry = pending.pop()
        if is_link(entry):
            target = normalize_link_path(os.readlink(entry))
            if target.is_absolute() and target.is_relative_to(source):
                raise ValueError(
                    f'Absolute link targets the source environment: '
                    f'{entry} -> {target}')
        elif entry.is_dir():
            pending.extend(entry.iterdir())


def plan_moves(source, destination):
    if (source == destination or source.is_relative_to(destination)
            or destination.is_relative_to(source)):
        raise ValueError(
            'Source and destination must be separate, non-nested directories')
    if not destination.is_dir():
        raise ValueError(f'Missing Python venv directory: {destination}')
    if not os.path.lexists(source):
        return [], []
    if (not source.is_dir()
            or source.stat().st_dev != destination.stat().st_dev):
        raise ValueError(
            'Source must be a directory on the same filesystem as the venv')

    if ((source / 'Scripts' / 'node.exe').exists()
            and (destination / 'Scripts' / 'node.exe').exists()):
        raise ValueError(
            'Both source and destination contain node.exe; '
            'cannot safely combine Node installations')

    moves = []
    skipped = []
    pending = [(source, destination)]
    while pending:
        origin, target = pending.pop()
        entries = sorted(
            origin.iterdir(), key=lambda path: path.name.casefold())
        for entry in entries:
            other = target / entry.name
            if not os.path.lexists(other):
                if (not entry.parent.resolve().is_relative_to(source)
                        or not other.parent.resolve().is_relative_to(
                            destination)):
                    raise ValueError(
                        f'Move would leave the source or destination: {entry}')
                validate_move_links(entry, source)
                moves.append((entry, other))
            elif is_directory(entry) and is_directory(other):
                pending.append((entry, other))
            elif is_directory(entry) != is_directory(other):
                raise ValueError(
                    'Incompatible file/directory collision: '
                    f'{entry} -> {other}')
            else:
                skipped.append(entry)
    return moves, skipped


def move_entries(moves):
    completed = []
    try:
        for origin, target in moves:
            # On Windows rename fails if the destination already exists.
            origin.rename(target)
            completed.append((origin, target))
    except OSError as error:
        failed = []
        for origin, target in reversed(completed):
            try:
                target.rename(origin)
            except OSError as rollback_error:
                failed.append(f'{target} -> {origin}: {rollback_error}')
        if failed:
            details = '\n'.join(failed)
            raise OSError(f'{error}\nCould not restore:\n{details}') from error
        raise


def validate_python_activation(scripts):
    for name, patterns in PYTHON_ACTIVATION.items():
        path = scripts / name
        if not path.is_file() or is_link(path):
            raise ValueError(f'Missing or unsafe Python activation script: '
                             f'{path}')
        content = path.read_bytes()
        if not all(re.search(pattern, content) for pattern in patterns):
            raise ValueError(f'Unsupported Python activation script: {path}')


def connect_bash_deactivation(path):
    content = path.read_bytes()
    deactivate = BASH_DEACTIVATE.search(content)
    if deactivate is None:
        raise ValueError(f'Unsupported Python activation script: {path}')
    hook = BASH_NODE_TEARDOWN.replace(b'\n', deactivate[1])
    offset = deactivate.end()
    if not content.startswith(hook, offset):
        path.write_bytes(content[:offset] + hook + content[offset:])


def activate_venv(destination):
    node = destination / 'Scripts' / 'node.exe'
    output = subprocess.check_output([str(node), '--version'], text=True)
    # nodeenv compares the numeric version of the installed binary.
    version = re.fullmatch(r'v?(\d+\.\d+\.\d+)(?:[-+]\S+)?', output.strip())
    if version is None:
        raise ValueError(f'Cannot determine installed Node version: {node}')
    nodeenv = Path(__file__).resolve().parents[1] / 'nodeenv.py'
    subprocess.run([
        sys.executable, str(nodeenv), '-p', str(destination),
        f'--node={version[1]}', '--config-file=', '--no-clean-src',
    ], check=True)
    connect_bash_deactivation(node.parent / 'activate')


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        '--source', type=Path, default=Path('env'),
        help='source Node environment (default: env in the working directory)')
    parser.add_argument(
        '--venv', type=Path, default=Path('.venv'),
        help='target Python venv (default: .venv in the working directory)')
    parser.add_argument(
        '--dry-run', action='store_true',
        help='validate and show changes without writing')
    args = parser.parse_args()
    if sys.platform != 'win32':
        parser.exit(
            1, 'Error: This migration utility supports Windows only.\n')

    try:
        source = args.source.resolve()
        destination = args.venv.resolve()
        moves, skipped = plan_moves(source, destination)
        scripts = destination / 'Scripts'

        def resulting_file(path):
            if os.path.lexists(path):
                return path
            return source / path.relative_to(destination)

        if not is_directory(scripts) or not (scripts / 'python.exe').is_file():
            raise ValueError(f'Missing Python venv Scripts: {scripts}')
        validate_python_activation(scripts)
        for name in ('node.exe', 'npm.cmd'):
            if not resulting_file(scripts / name).is_file():
                raise ValueError(
                    f'Missing {name} in {scripts} or {source / "Scripts"}')

        for name in ('predeactivate.bat', 'predeactivate.ps1'):
            existing = resulting_file(scripts / name)
            if os.path.lexists(existing):
                if is_link(existing) or not existing.is_file():
                    raise ValueError(
                        f'Activation script must be an ordinary file: '
                        f'{existing}')

        for entry in skipped:
            print(f'Skipped (destination exists): {entry}')
        if args.dry_run:
            for origin, target in moves:
                print(f'Would move: {origin} -> {target}')
            return

        move_entries(moves)
        for origin, target in moves:
            print(f'Moved: {origin} -> {target}')
        activate_venv(destination)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Error: {error}\n')

    print('Migration and activation completed successfully.')
    if not skipped and source.is_dir():
        print(f'You can now delete the source directory: {source}')


if __name__ == '__main__':
    main()
