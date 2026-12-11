"""Offline tests for merging a Windows Node environment into a Python venv."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock
import venv

import pytest

import nodeenv
from tests.nodeenv_test import _git_bash


UTILITY = (Path(__file__).resolve().parents[1] / 'utils' /
           'integrate_nodeenv.py')
SPEC = importlib.util.spec_from_file_location('integrate_nodeenv', UTILITY)
migration = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(migration)

WINDOWS = pytest.mark.skipif(os.name != 'nt', reason='Windows-only utility')
ACTIVATORS = ('activate', 'activate.bat', 'deactivate.bat', 'Activate.ps1')


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def snapshot(root):
    entries = {}
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            relative = path.relative_to(root)
            if migration.is_link(path):
                entries[relative] = ('link', os.readlink(path))
            elif path.is_dir():
                entries[relative] = None
                pending.append(path)
            else:
                entries[relative] = path.read_bytes()
    return entries


def directory_link(path, target, kind):
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == 'symlink':
        try:
            path.symlink_to(target, target_is_directory=True)
        except OSError:
            pytest.skip('Creating a directory symlink is unavailable')
    else:
        result = subprocess.run(
            ['cmd.exe', '/d', '/c', 'mklink', '/J', str(path), str(target)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
        if result.returncode:
            pytest.skip('Creating a directory junction is unavailable')


@pytest.fixture
def environments(tmp_path):
    source = tmp_path / 'env'
    destination = tmp_path / '.venv'
    venv.EnvBuilder(with_pip=False).create(destination)
    write(source / 'Scripts' / 'node.exe', b'fake Node executable')
    write(source / 'Scripts' / 'npm.cmd', b'fake npm command')
    return source, destination


def invoke(monkeypatch, *options):
    monkeypatch.setattr(sys, 'argv', [str(UTILITY), *map(str, options)])
    migration.main()


@pytest.fixture
def activate(monkeypatch):
    activate_venv = Mock()
    monkeypatch.setattr(migration, 'activate_venv', activate_venv)
    return activate_venv


def install_nodeenv_scripts(monkeypatch, destination, *options):
    with monkeypatch.context() as args:
        args.setattr(sys, 'argv', [
            'nodeenv', '--config-file=', *options, str(destination),
        ])
        nodeenv.install_activate(str(destination), nodeenv.parse_args())


@pytest.mark.parametrize('relationship', ['same', 'source-in', 'venv-in'])
def test_overlapping_environments_are_rejected(tmp_path, relationship):
    source = tmp_path / 'env'
    source.mkdir()
    if relationship == 'same':
        destination = source
    elif relationship == 'source-in':
        destination = tmp_path
    else:
        destination = source / '.venv'
        destination.mkdir()
    with pytest.raises(ValueError, match='separate'):
        migration.plan_moves(source, destination)


@WINDOWS
@pytest.mark.parametrize('dry_run', [False, True])
def test_existing_node_installations_are_rejected_before_moving(
        environments, activate, monkeypatch, capsys, dry_run):
    source, destination = environments
    write(destination / 'Scripts' / 'node.exe', b'existing Node')
    write(source / 'Scripts' / 'node_modules' / 'npm' / 'new.js', b'new')
    write(destination / 'Scripts' / 'node_modules' / 'npm' / 'old.js', b'old')
    before = snapshot(source.parent)
    options = ['--source', source, '--venv', destination]
    if dry_run:
        options.append('--dry-run')

    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, *options)

    assert error.value.code == 1
    assert 'Both source and destination contain node.exe' in (
        capsys.readouterr().err)
    assert snapshot(source.parent) == before
    activate.assert_not_called()


@WINDOWS
def test_retry_after_failed_activation(environments, activate, monkeypatch):
    source, destination = environments
    activate.side_effect = [OSError('activation failed'), None]

    with pytest.raises(SystemExit):
        invoke(monkeypatch, '--source', source, '--venv', destination)

    assert not (source / 'Scripts' / 'node.exe').exists()
    invoke(monkeypatch, '--source', source, '--venv', destination)
    assert activate.call_count == 2
    assert (destination / 'Scripts' / 'node.exe').is_file()


@pytest.mark.parametrize('source_is_directory', [False, True])
def test_file_directory_collision_is_rejected(tmp_path, source_is_directory):
    source = tmp_path / 'env'
    destination = tmp_path / '.venv'
    source.mkdir()
    destination.mkdir()
    directory = source if source_is_directory else destination
    file_root = destination if source_is_directory else source
    (directory / 'conflict').mkdir()
    write(file_root / 'conflict', b'preserve this file')

    with pytest.raises(ValueError, match='file/directory collision'):
        migration.plan_moves(source, destination)


@WINDOWS
def test_junction_is_planned_as_an_entry_without_traversing_it(tmp_path):
    source = tmp_path / 'env'
    destination = tmp_path / '.venv'
    external = tmp_path / 'external'
    source.mkdir()
    destination.mkdir()
    write(external / 'keep.txt', b'outside environment')
    junction = source / 'linked'
    directory_link(junction, external, 'junction')

    assert migration.plan_moves(source, destination) == (
        [(junction, destination / 'linked')], [],
    )


@WINDOWS
@pytest.mark.parametrize('kind', ['symlink', 'junction'])
@pytest.mark.parametrize('nested', [False, True], ids=['direct', 'nested'])
@pytest.mark.parametrize('dry_run', [False, True], ids=['run', 'dry-run'])
def test_absolute_internal_link_rejected_before_moves(
        environments, activate, monkeypatch, capsys, kind, nested, dry_run):
    source, destination = environments
    target = source / 'target'
    write(target / 'keep.txt', b'original target')
    write(source / '000-first.txt', b'move candidate before link')
    parent = source / 'payload' / 'deeper' if nested else source
    link = parent / 'linked'
    directory_link(link, target.resolve(), kind)
    before = snapshot(source.parent)
    options = ('--dry-run',) if dry_run else ()

    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, '--source', source, '--venv', destination,
               *options)

    assert error.value.code == 1
    assert snapshot(source.parent) == before
    assert (link / 'keep.txt').read_bytes() == b'original target'
    activate.assert_not_called()
    output = capsys.readouterr()
    assert str(link) in output.err
    assert 'Moved:' not in output.out
    assert 'Would move:' not in output.out
    assert 'You can now delete' not in output.out


@pytest.mark.parametrize('nested', [False, True], ids=['direct', 'nested'])
def test_absolute_internal_link_metadata_rejected(
        tmp_path, monkeypatch, nested):
    source = tmp_path / 'env'
    destination = tmp_path / '.venv'
    destination.mkdir()
    target = source / 'target'
    write(target / 'keep.txt', b'original target')
    parent = source / 'payload' / 'deeper' if nested else source
    link = parent / 'linked'
    write(link, b'symlink metadata placeholder')
    before = snapshot(tmp_path)
    is_symlink = Path.is_symlink
    readlink = os.readlink

    def stored_is_symlink(path):
        return path == link or is_symlink(path)

    def stored_readlink(path, *args, **kwargs):
        if Path(path) == link:
            return str(target)
        return readlink(path, *args, **kwargs)

    # Substitute only OS metadata when Windows denies symlink creation.
    with monkeypatch.context() as metadata:
        metadata.setattr(Path, 'is_symlink', stored_is_symlink)
        metadata.setattr(os, 'readlink', stored_readlink)
        with pytest.raises(ValueError, match='Absolute link') as error:
            migration.plan_moves(source, destination)
        assert str(link) in str(error.value)

    assert snapshot(tmp_path) == before


@WINDOWS
@pytest.mark.parametrize('kind, external', [
    ('symlink', False), ('symlink', True), ('junction', True),
], ids=['relative-internal', 'absolute-external', 'external-junction'])
def test_supported_link_is_kept_in_planned_subtree(tmp_path, kind, external):
    source = tmp_path / 'env'
    destination = tmp_path / '.venv'
    payload = source / 'payload'
    destination.mkdir()
    target = tmp_path / 'external' if external else payload / 'target'
    write(target / 'keep.txt', b'original target')
    directory_link(payload / 'linked', target if external else 'target', kind)

    assert migration.plan_moves(source, destination) == (
        [(payload, destination / 'payload')], [],
    )
    assert (target / 'keep.txt').read_bytes() == b'original target'


def test_non_windows_cli_refuses_without_modifying_files(
        environments, monkeypatch, capsys):
    source, destination = environments
    before = snapshot(source.parent)
    monkeypatch.setattr(sys, 'platform', 'linux')
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, '--source', source, '--venv', destination)
    assert error.value.code == 1
    assert snapshot(source.parent) == before
    assert 'Windows only' in capsys.readouterr().err


@WINDOWS
def test_dry_run_reports_moves_and_skips_without_changing_files(
        environments, activate, monkeypatch, capsys):
    source, destination = environments
    write(source / 'settings.ini', b'old')
    write(destination / 'settings.ini', b'current')
    before = snapshot(source.parent)

    invoke(monkeypatch, '--source', source, '--venv', destination, '--dry-run')

    assert snapshot(source.parent) == before
    activate.assert_not_called()
    output = capsys.readouterr().out
    assert 'Would move:' in output
    assert 'settings.ini' in output
    assert 'skip' in output.lower()
    assert 'You can now delete' not in output


@WINDOWS
@pytest.mark.parametrize('name', ACTIVATORS)
@pytest.mark.parametrize('state', ['missing', 'source-only', 'unsupported'])
@pytest.mark.parametrize('dry_run', [False, True], ids=['run', 'dry-run'])
def test_requires_original_python_activators(
        environments, activate, monkeypatch, capsys, name, state, dry_run):
    source, destination = environments
    activator = destination / 'Scripts' / name
    if state == 'unsupported':
        activator.write_bytes(b'# custom script without Python activation\n')
    else:
        activator.unlink()
        if state == 'source-only':
            install_nodeenv_scripts(monkeypatch, source)
    before = snapshot(source.parent)
    options = ('--dry-run',) if dry_run else ()

    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, '--source', source, '--venv', destination,
               *options)

    assert error.value.code == 1
    assert snapshot(source.parent) == before
    activate.assert_not_called()
    output = capsys.readouterr()
    assert str(activator.resolve()) in output.err
    assert 'Would move:' not in output.out
    assert 'You can now delete' not in output.out


@WINDOWS
@pytest.mark.parametrize('with_collision', [False, True])
def test_migration_and_source_cleanup_advice(
        environments, activate, monkeypatch, capsys, with_collision):
    source, destination = environments
    write(source / 'lib' / 'nested' / 'module.js', b'module')
    (source / 'empty').mkdir()
    activator = destination / 'Scripts' / 'activate.bat'
    original = activator.read_bytes()
    if with_collision:
        write(source / 'Scripts' / 'activate.bat', b'Node activation')

    def check_node_is_in_place(venv):
        assert (venv / 'Scripts' / 'node.exe').is_file()
        assert (venv / 'Scripts' / 'npm.cmd').is_file()

    activate.side_effect = check_node_is_in_place
    monkeypatch.chdir(source.parent)
    invoke(monkeypatch)

    activate.assert_called_once_with(destination.resolve())
    assert (destination / 'Scripts' / 'node.exe').read_bytes() == (
        b'fake Node executable'
    )
    assert (destination / 'lib' / 'nested' / 'module.js').read_bytes() == (
        b'module'
    )
    assert (destination / 'empty').is_dir()
    assert not (source / 'Scripts' / 'node.exe').exists()
    assert not (source / 'lib' / 'nested').exists()
    assert not (source / 'empty').exists()
    output = capsys.readouterr().out
    if with_collision:
        assert (source / 'Scripts' / 'activate.bat').read_bytes() == (
            b'Node activation'
        )
        assert activator.read_bytes() == original
        assert 'activate.bat' in output
        assert 'skip' in output.lower()
        assert 'You can now delete' not in output
    else:
        assert source.is_dir()
        assert 'You can now delete' in output


@WINDOWS
def test_failed_rename_reverses_an_earlier_move(
        environments, activate, monkeypatch, capsys):
    source, destination = environments
    before = snapshot(source.parent)
    rename = Path.rename
    attempted = []

    def fail_second(path, target):
        attempted.append((path, target))
        if len(attempted) == 2:
            raise OSError('simulated locked file')
        return rename(path, target)

    monkeypatch.setattr(Path, 'rename', fail_second)
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, '--source', source, '--venv', destination)

    assert error.value.code == 1
    assert attempted[2] == attempted[0][::-1]
    assert snapshot(source.parent) == before
    activate.assert_not_called()
    output = capsys.readouterr()
    assert 'simulated locked file' in output.err
    assert 'You can now delete' not in output.out


@WINDOWS
def test_failed_activation_does_not_advise_deleting_source(
        environments, activate, monkeypatch, capsys):
    source, destination = environments
    activate.side_effect = OSError('simulated nodeenv failure')

    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, '--source', source, '--venv', destination)

    assert error.value.code == 1
    output = capsys.readouterr()
    assert 'simulated nodeenv failure' in output.err
    assert 'You can now delete' not in output.out


@WINDOWS
def test_git_bash_deactivate_restores_both_environments(
        environments, monkeypatch):
    bash = _git_bash()
    if bash is None:
        pytest.skip('Git Bash is unavailable')
    source, destination = environments
    node = source / 'Scripts' / 'node.exe'
    node.rename(destination / 'Scripts' / 'node.exe')
    install_nodeenv_scripts(monkeypatch, destination, '-p')
    migration.connect_bash_deactivation(destination / 'Scripts' / 'activate')

    probe = source.parent / 'probe.sh'
    probe.write_bytes(b'''set -ex
unset VIRTUAL_ENV NODE_VIRTUAL_ENV _OLD_VIRTUAL_PATH _OLD_NODE_VIRTUAL_PATH
export PATH="/usr/bin:$PATH"
export NODE_PATH=outer-node-path
export NPM_CONFIG_PREFIX=outer-prefix
export npm_config_prefix=outer-prefix-lower
baseline=$PATH
for step in 1 2; do
    source .venv/Scripts/activate
    [[ -n $VIRTUAL_ENV && -n $NODE_VIRTUAL_ENV ]]
    [[ $PATH != "$baseline" && $NODE_PATH != outer-node-path ]]
    deactivate
    [[ ! ${VIRTUAL_ENV+x} && ! ${NODE_VIRTUAL_ENV+x} ]]
    [[ $PATH == "$baseline" && $NODE_PATH == outer-node-path ]]
    [[ $NPM_CONFIG_PREFIX == outer-prefix ]]
    [[ $npm_config_prefix == outer-prefix-lower ]]
done
''')
    result = subprocess.run(
        [bash, '--noprofile', '--norc', probe.name], cwd=probe.parent,
        capture_output=True, text=True, errors='replace')
    assert result.returncode == 0, result.stderr
