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
    return {
        path.relative_to(root): None if path.is_dir() else path.read_bytes()
        for path in root.rglob('*')
    }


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
    result = subprocess.run(
        ['cmd.exe', '/d', '/c', 'mklink', '/J', str(junction), str(external)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        pytest.skip('Creating a directory junction is unavailable')

    assert migration.plan_moves(source, destination) == (
        [(junction, destination / 'linked')], [],
    )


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
