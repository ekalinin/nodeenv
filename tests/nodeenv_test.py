from shlex import quote as _quote
import _thread
import configparser
import contextlib
import http.server
import io
import json
import logging
import os.path
import pathlib
import shutil
import socket
import subprocess
import sys
import platform
import ssl
import tarfile
import threading
import time
import zipfile

from unittest import mock
import pytest

import nodeenv
from nodeenv import IncompleteRead

HERE = os.path.abspath(os.path.dirname(__file__))

ENV_COMMANDS = ('node', 'npm', 'npx')


def _resolve_and_run(activate, command):
    """
    Source `activate`, then report where `command` resolves and what
    `command --version` prints.
    """
    script = '. {0} && command -v {1} && {1} --version'.format(
        _quote(activate), command)
    out = subprocess.check_output(['sh', '-c', script])
    lines = out.decode('utf-8').splitlines()
    assert len(lines) == 2, \
        '%s: expected a path and a version, got %r' % (command, lines)
    resolved, version = lines
    # `command -v` prints a bare name for a builtin or a shell function,
    # which os.path.realpath() would resolve against the cwd instead of
    # rejecting.  Refuse anything that is not already a path.
    assert os.path.isabs(resolved), \
        '%s resolved to %r, not an absolute path' % (command, resolved)
    return resolved, version


def _git_bash():
    """
    Path of the git-bash executable, or None.

    The CI job already runs inside git-bash and passes its own shell in
    NODEENV_GIT_BASH.  Outside it `bash` from PATH is used, unless that
    is the WSL launcher shipped in System32: with no distribution
    installed it answers "Windows Subsystem for Linux has no installed
    distributions" and exits 1.  git-bash also ships sh.exe, which
    System32 does not, so bash.exe is looked for next to it as well.
    """
    from_env = os.environ.get('NODEENV_GIT_BASH')
    if from_env:
        return from_env

    system_root = os.environ.get('SystemRoot', r'C:\Windows').lower()
    candidates = []
    on_path = shutil.which('bash')
    if on_path and not on_path.lower().startswith(system_root):
        candidates.append(on_path)
    sh = shutil.which('sh')
    if sh:
        candidates.append(os.path.join(os.path.dirname(sh), 'bash.exe'))

    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return None


def _inside(path, env_dir):
    """
    Is `path` inside `env_dir`?

    Both sides are resolved first: bin/activate derives NODE_VIRTUAL_ENV
    with `cd -P`, so a tmpdir under /tmp comes back as /private/tmp on
    macOS and a plain comparison would fail.
    """
    return os.path.realpath(path).startswith(
        os.path.realpath(env_dir) + os.sep)


def _assert_resolve_inside(env_dir, commands=ENV_COMMANDS):
    """
    Source `env_dir`/bin/activate and check that each of `commands`
    resolves inside `env_dir` and prints a version.
    """
    activate = os.path.join(env_dir, 'bin', 'activate')
    for command in commands:
        resolved, version = _resolve_and_run(activate, command)
        assert _inside(resolved, env_dir), \
            '%s resolved to %s, outside %s' % (command, resolved, env_dir)
        assert version, '%s --version printed nothing' % command


def _python_virtualenv(tmpdir):
    """
    Create a python virtualenv for `nodeenv -p` and return its path.
    """
    venv = tmpdir.join('venv').strpath
    subprocess.check_call(
        [sys.executable, '-m', 'venv', '--without-pip', venv])
    return venv


def _nodeenv_in_virtualenv(venv, *args):
    """
    Run `nodeenv -p` as a shell with `venv` activated would.

    -p without a directory takes the virtualenv from VIRTUAL_ENV, which
    is always replaced here: run from an activated env-dev, nodeenv would
    install node into env-dev otherwise.
    """
    env = dict(os.environ, VIRTUAL_ENV=venv)
    env['PATH'] = os.path.join(venv, 'bin') + os.pathsep + env['PATH']
    subprocess.check_call((
        'coverage', 'run', '-p',
        '-m', 'nodeenv', '-p',
    ) + args, env=env)


@pytest.mark.integration
def test_smoke(tmpdir):
    nenv_path = tmpdir.join('nenv').strpath
    subprocess.check_call([
        # Enable coverage
        'coverage', 'run', '-p',
        '-m', 'nodeenv', '--prebuilt', nenv_path,
    ])
    assert os.path.exists(nenv_path)
    if sys.platform == 'win32':
        # on Windows nodeenv installs into Scripts/, the posix activate
        # written there is covered by test_smoke_git_bash
        subprocess.check_call([
            os.path.join(nenv_path, 'Scripts', 'node.exe'), '--version',
        ])
    else:
        # `node --version` alone would pass even if activation did
        # nothing, because a system node would answer it.  Check where
        # each command resolves, not just that it runs.
        activate = os.path.join(nenv_path, 'bin', 'activate')
        for command in ENV_COMMANDS:
            resolved, version = _resolve_and_run(activate, command)
            assert _inside(resolved, nenv_path), \
                '%s resolved to %s, outside %s' % (
                    command, resolved, nenv_path)
            assert version, '%s --version printed nothing' % command


@pytest.mark.integration
@pytest.mark.skipif(
    sys.platform != 'win32', reason='git-bash only exists on Windows')
def test_smoke_git_bash(tmpdir):
    """
    The posix activate written on Windows has to work from git-bash.
    https://github.com/ekalinin/nodeenv/issues/226
    """
    bash = _git_bash()
    assert bash, 'git-bash not found, this test would prove nothing'

    nenv_path = tmpdir.join('nenv').strpath
    subprocess.check_call([
        'coverage', 'run', '-p',
        '-m', 'nodeenv', '--prebuilt', nenv_path,
    ])

    # bash reads the script from a file: passing it inline would put the
    # quoting rules of two command line parsers between the test and what
    # the shell ends up running.  `set -x` sends a trace to stderr, which
    # is only reported when the probe fails.
    # node.exe and npm answer with native paths, so both can be compared
    # with the environment directory as python knows it.
    probe = tmpdir.join('probe.sh')
    probe.write(
        'set -ex\n'
        '. "%s/Scripts/activate"\n'
        'node -p "process.execPath"\n'
        'npm root -g\n' % nenv_path.replace(os.sep, '/')
    )
    proc = subprocess.run(
        [bash, probe.strpath.replace(os.sep, '/')],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    report = 'exit %s\n--- stdout ---\n%s\n--- stderr ---\n%s' % (
        proc.returncode,
        proc.stdout.decode('utf-8', 'replace'),
        proc.stderr.decode('utf-8', 'replace'))

    assert proc.returncode == 0, report
    node_exe, npm_root = proc.stdout.decode('utf-8').splitlines()[-2:]
    assert _inside(node_exe, nenv_path), \
        'node resolved to %s, outside %s' % (node_exe, nenv_path)
    # npm would answer with a path outside the environment if activate
    # had left it a posix prefix it cannot read
    assert _inside(npm_root, nenv_path), \
        'npm root -g is %s, outside %s' % (npm_root, nenv_path)


@pytest.mark.integration
@pytest.mark.skipif(
    sys.platform != 'win32', reason='install_npm_win only runs on Windows')
@pytest.mark.parametrize('versions', (
    # the command from the issue
    ['--node=17.4.0', '--npm=8.3.1'],
    # --npm defaults to latest
    [],
), ids=('issue', 'default'))
def test_smoke_with_npm_win(tmpdir, versions):
    """
    The npm --with-npm installs on Windows has to install packages, not
    only answer `npm --version`.
    https://github.com/ekalinin/nodeenv/issues/310
    """
    nenv_path = tmpdir.join('nenv').strpath
    subprocess.check_call([
        'coverage', 'run', '-p',
        '-m', 'nodeenv', '--prebuilt', '--with-npm',
    ] + versions + [nenv_path])

    # the steps of the issue: activate.bat, then npm in a project
    project = tmpdir.mkdir('project')
    project.join('package.json').write('{"name": "p", "version": "1.0.0"}')
    probe = tmpdir.join('probe.bat')
    probe.write(
        '@echo off\n'
        'call "%s\\Scripts\\activate.bat"\n'
        'call npm --version > npm-version.txt\n'
        'if errorlevel 1 exit /b 1\n'
        'call npm install is-number --no-audit --no-fund\n' % nenv_path)
    proc = subprocess.run(
        ['cmd', '/c', probe.strpath], cwd=project.strpath,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    report = 'exit %s\n--- stdout ---\n%s\n--- stderr ---\n%s' % (
        proc.returncode,
        proc.stdout.decode('utf-8', 'replace'),
        proc.stderr.decode('utf-8', 'replace'))

    assert proc.returncode == 0, report
    # the npm that ran is the one in the environment, not one the runner
    # has on PATH
    npm_package = os.path.join(
        nenv_path, 'Scripts', 'node_modules', 'npm', 'package.json')
    with open(npm_package) as f:
        installed = json.load(f)['version']
    assert project.join('npm-version.txt').read().strip() == installed, \
        report
    assert project.join('node_modules', 'is-number').check(dir=1), report


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == 'win32', reason='-n system is posix only')
def test_smoke_n_system_special_chars(tmpdir):
    nenv_path = tmpdir.join('nenv (production env)').strpath
    subprocess.check_call((
        'coverage', 'run', '-p',
        '-m', 'nodeenv', '-n', 'system', nenv_path,
    ))
    assert os.path.exists(nenv_path)
    # node only: with `-n system` nodeenv writes a node shim and nothing
    # else, so npm and npx legitimately resolve outside the environment.
    # Whether `-n system` should provide them too is an open question
    # about nodeenv, so this test pins neither answer.
    activate = os.path.join(nenv_path, 'bin', 'activate')
    resolved, version = _resolve_and_run(activate, 'node')
    assert _inside(resolved, nenv_path), \
        'node resolved to %s, outside %s' % (resolved, nenv_path)
    assert version, 'node --version printed nothing'


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == 'win32', reason='activate is posix only')
@pytest.mark.parametrize('dir_name', ('öäü', 'test dir'),
                         ids=('unicode', 'space'))
def test_smoke_special_dir_names(tmpdir, dir_name):
    """
    https://github.com/ekalinin/nodeenv/issues/49
    https://github.com/ekalinin/nodeenv/issues/187
    """
    nenv_path = tmpdir.mkdir(dir_name).join('env').strpath
    subprocess.check_call((
        'coverage', 'run', '-p',
        '-m', 'nodeenv', '--prebuilt', nenv_path,
    ))
    _assert_resolve_inside(nenv_path)


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == 'win32', reason='activate is posix only')
def test_smoke_python_virtualenv(tmpdir):
    """
    `nodeenv -p` installs node into the activated python virtualenv, and
    its activate puts node, npm and npx on PATH.
    """
    venv = _python_virtualenv(tmpdir)
    _nodeenv_in_virtualenv(venv, '--prebuilt')
    _assert_resolve_inside(venv)


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == 'win32', reason='-n system is posix only')
def test_smoke_python_virtualenv_n_system(tmpdir):
    """
    `nodeenv -p --node=system` writes a node shim into the activated
    python virtualenv.  The Makefile target it replaces pointed at
    https://github.com/ekalinin/nodeenv/issues/43
    """
    venv = _python_virtualenv(tmpdir)
    _nodeenv_in_virtualenv(venv, '--node=system')
    # node only, see test_smoke_n_system_special_chars
    _assert_resolve_inside(venv, ('node',))


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == 'win32', reason='activate is posix only')
def test_smoke_python_virtualenv_freeze(tmpdir):
    """
    `freeze` lists a package installed with `npm install -g` in the
    python virtualenv, and only that package: neither npm, which comes
    with node, nor the dependencies of sitemap.
    """
    venv = _python_virtualenv(tmpdir)
    _nodeenv_in_virtualenv(venv, '--prebuilt')

    # npm reports on stdout too, so its output goes to stderr to leave
    # stdout to `freeze`
    script = (
        '. {0} && '
        'npm install -g sitemap --no-audit --no-fund >&2 && '
        'freeze'.format(_quote(os.path.join(venv, 'bin', 'activate'))))
    proc = subprocess.run(
        ['sh', '-c', script], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    report = 'exit %s\n--- stdout ---\n%s\n--- stderr ---\n%s' % (
        proc.returncode,
        proc.stdout.decode('utf-8', 'replace'),
        proc.stderr.decode('utf-8', 'replace'))

    assert proc.returncode == 0, report
    frozen = proc.stdout.decode('utf-8').splitlines()
    assert len(frozen) == 1 and frozen[0].startswith('sitemap@'), report
    assert os.path.isdir(
        os.path.join(venv, 'lib', 'node_modules', 'sitemap')), report


@pytest.mark.integration
@pytest.mark.skipif(sys.platform == 'win32', reason='activate is posix only')
def test_smoke_python_virtualenv_twice(tmpdir):
    """
    Installing node again over the links the first install left in the
    python virtualenv doesn't fail on them.
    https://github.com/ekalinin/nodeenv/issues/189
    """
    venv = _python_virtualenv(tmpdir)
    _nodeenv_in_virtualenv(venv, '--prebuilt')
    # without --force the second run finds the same node installed and
    # skips the install, so it would never copy over the links
    _nodeenv_in_virtualenv(venv, '--prebuilt', '--force')
    _assert_resolve_inside(venv)


@pytest.fixture
def mock_index_json():
    # retrieved 2019-12-31
    with open(os.path.join(HERE, 'nodejs_index.json'), 'rb') as f:
        with mock.patch.object(nodeenv, 'urlopen', return_value=f):
            yield


@pytest.fixture
def mock_index_json_alpha():
    # the first entry of nodejs.org's index.json on 2026-10-29
    # https://github.com/ekalinin/nodeenv/issues/453
    alpha = {
        'version': 'v27.0.0-alpha.0.0.0', 'date': '2026-10-29',
        'files': [
            'aix-ppc64', 'headers', 'linux-arm64', 'linux-ppc64le',
            'linux-s390x', 'linux-x64', 'linux-x64-musl', 'osx-arm64-tar',
            'osx-x64-pkg', 'src', 'win-arm64-7z', 'win-arm64-zip',
            'win-x64-7z', 'win-x64-exe', 'win-x64-msi', 'win-x64-zip',
        ],
        'npm': '12.1.0', 'v8': '15.6.75.25', 'uv': '1.52.1',
        'zlib': '1.3.2.1-motley', 'openssl': '4.1.0', 'modules': '153',
        'lts': False, 'security': False,
    }
    with open(os.path.join(HERE, 'nodejs_index.json'), 'rb') as f:
        index = json.load(f)
    body = io.BytesIO(json.dumps([alpha] + index).encode('utf-8'))
    with mock.patch.object(nodeenv, 'urlopen', return_value=body):
        yield


@pytest.fixture
def cap_logging_info():
    with mock.patch.object(nodeenv.logger, 'info') as mck:
        yield mck


@pytest.fixture
def mock_host_platform():
    with mock.patch.object(nodeenv, 'is_x86_64_musl', return_value=False):
        with mock.patch.object(nodeenv, 'is_riscv64', return_value=False):
            yield


@pytest.fixture
def mock_riscv64_platform():
    with mock.patch.object(nodeenv, 'is_x86_64_musl', return_value=False):
        with mock.patch.object(nodeenv, 'is_riscv64', return_value=True):
            yield


@pytest.fixture
def mock_musl_platform():
    with mock.patch.object(nodeenv, 'is_x86_64_musl', return_value=True):
        with mock.patch.object(nodeenv, 'is_riscv64', return_value=False):
            yield


@pytest.mark.usefixtures('mock_index_json')
def test_get_node_versions():
    versions = nodeenv.get_node_versions()
    # there are a lot of versions, just some sanity checks here
    assert len(versions) == 485
    assert versions[:3] == ['0.1.14', '0.1.15', '0.1.16']
    assert versions[-3:] == ['13.3.0', '13.4.0', '13.5.0']


@pytest.mark.usefixtures('mock_index_json')
def test_print_node_versions(capsys):
    nodeenv.print_node_versions()
    printed = capsys.readouterr().out
    assert printed.startswith(
        '0.1.14\t0.1.15\t0.1.16\t0.1.17\t0.1.18\t0.1.19\t0.1.20\t0.1.21\n'
    )
    assert printed.endswith('\n13.1.0\t13.2.0\t13.3.0\t13.4.0\t13.5.0\n')
    tabs_per_line = [line.count('\t') for line in printed.splitlines()]
    # 8 items per line = 7 tabs
    # The last line contains the remaining 5 items
    assert tabs_per_line == [7] * 60 + [4]


def test_logger_leaves_other_stream_handlers_alone():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.terminator = ' <end>'
    handler.handle(logging.makeLogRecord({'msg': 'hello'}))
    assert stream.getvalue() == 'hello <end>'


def test_logger_continued_record_has_no_newline():
    stream = io.StringIO()
    handler, = nodeenv.logger.handlers
    with mock.patch.object(handler, 'stream', stream):
        nodeenv.logger.info(' * Install ... ', extra=dict(continued=True))
        nodeenv.logger.info('done.')
    assert stream.getvalue() == ' * Install ... done.\n'


@pytest.mark.parametrize('continued', (False, True))
def test_logger_unavailable_stream_calls_handle_error(continued):
    handler = nodeenv._StreamHandler(io.StringIO())
    handler.stream = None
    record = logging.makeLogRecord({'msg': 'hello', 'continued': continued})
    with mock.patch.object(handler, 'handleError') as handle_error:
        handler.handle(record)
    handle_error.assert_called_once_with(record)


@pytest.mark.parametrize('continued', (False, True))
def test_logger_failed_write_calls_handle_error(continued):
    stream = mock.Mock()
    stream.write.side_effect = OSError('write failed')
    handler = nodeenv._StreamHandler(stream)
    record = logging.makeLogRecord({'msg': 'hello', 'continued': continued})
    with mock.patch.object(handler, 'handleError') as handle_error:
        handler.handle(record)
    handle_error.assert_called_once_with(record)


def test_predeactivate_hook(tmpdir):
    # Throw error if the environment directory is not a string
    with pytest.raises((TypeError, AttributeError)):
        nodeenv.set_predeactivate_hook(1)
    # Throw error if environment directory has no bin path
    with pytest.raises((OSError, IOError)):
        nodeenv.set_predeactivate_hook(tmpdir.strpath)

    if nodeenv.is_WIN:
        tmpdir.mkdir('Scripts')
        nodeenv.set_predeactivate_hook(tmpdir.strpath)
        # Check BAT file
        p_bat = tmpdir.join('Scripts').join('predeactivate.bat')
        assert p_bat.exists()
        content_bat = p_bat.read()
        assert 'deactivate.bat' in content_bat
        # Check PS1 file
        p_ps1 = tmpdir.join('Scripts').join('predeactivate.ps1')
        assert p_ps1.exists()
        assert 'deactivate' in p_ps1.read()
    else:
        tmpdir.mkdir('bin')
        nodeenv.set_predeactivate_hook(tmpdir.strpath)
        p = tmpdir.join('bin').join('predeactivate')
        assert 'deactivate_node' in p.read()


def test_predeactivate_hook_is_idempotent(tmpdir):
    if nodeenv.is_WIN:
        tmpdir.mkdir('Scripts')
        nodeenv.set_predeactivate_hook(tmpdir.strpath)
        nodeenv.set_predeactivate_hook(tmpdir.strpath)
        p_bat = tmpdir.join('Scripts').join('predeactivate.bat')
        assert p_bat.read() == nodeenv.PREDEACTIVATE_BAT
        p_ps1 = tmpdir.join('Scripts').join('predeactivate.ps1')
        assert p_ps1.read() == nodeenv.PREDEACTIVATE_PS1
    else:
        tmpdir.mkdir('bin')
        nodeenv.set_predeactivate_hook(tmpdir.strpath)
        nodeenv.set_predeactivate_hook(tmpdir.strpath)
        p = tmpdir.join('bin').join('predeactivate')
        assert p.read() == nodeenv.PREDEACTIVATE_SH


def _node_bin(tmpdir):
    if nodeenv.is_WIN:
        return tmpdir.mkdir('Scripts').join('node.exe')
    return tmpdir.mkdir('bin').join('node')


def test_get_installed_node_version_missing(tmpdir):
    assert nodeenv.get_installed_node_version(str(tmpdir)) is None


def test_get_installed_node_version_shim(tmpdir):
    _node_bin(tmpdir).write(nodeenv.SHIM)
    assert nodeenv.get_installed_node_version(str(tmpdir)) is None


def test_get_installed_node_version_binary(tmpdir):
    _node_bin(tmpdir).write_binary(b'\x7fELF fake node binary')
    proc = mock.Mock()
    proc.communicate.return_value = (b'v26.9.0\n', b'')
    with mock.patch.object(nodeenv.subprocess, 'Popen', return_value=proc):
        assert nodeenv.get_installed_node_version(str(tmpdir)) == (26, 9, 0)


def _make_opts(extra):
    with mock.patch.object(sys, 'argv', ['nodeenv'] + extra):
        return nodeenv.parse_args()


def _count_install_node(tmpdir, opts, installed):
    with mock.patch.object(nodeenv, 'install_node') as install_node, \
            mock.patch.object(nodeenv, 'install_activate'), \
            mock.patch.object(nodeenv, 'install_npm'), \
            mock.patch.object(nodeenv, 'install_npm_win'), \
            mock.patch.object(nodeenv, 'set_predeactivate_hook'), \
            mock.patch.object(nodeenv, 'get_installed_node_version',
                              return_value=installed):
        nodeenv.create_environment(str(tmpdir), opts)
    return install_node.call_count


def test_create_environment_skips_installed_node(tmpdir):
    opts = _make_opts(['--node', '26.9.0', '-p'])
    assert _count_install_node(tmpdir, opts, (26, 9, 0)) == 0


def test_create_environment_installs_other_version(tmpdir):
    opts = _make_opts(['--node', '26.9.0', '-p'])
    assert _count_install_node(tmpdir, opts, (24, 0, 0)) == 1


def test_create_environment_installs_when_absent(tmpdir):
    opts = _make_opts(['--node', '26.9.0', '-p'])
    assert _count_install_node(tmpdir, opts, None) == 1


def test_create_environment_force_reinstalls_node(tmpdir):
    opts = _make_opts(['--node', '26.9.0', '-p', '--force'])
    assert _count_install_node(tmpdir, opts, (26, 9, 0)) == 1


def test_mirror_option(capsys):
    urls = [('https://npm.taobao.org/mirrors/node',
             'https://npm.taobao.org/mirrors/node/index.json'),
            ('npm.some-mirror.com',
             'https://npm.some-mirror.com/download/release/index.json'),
            ('',
             'https://nodejs.org/download/release/index.json')]
    # Check if running on musl system and delete last mirror if it is
    if nodeenv.is_x86_64_musl():
        urls.pop()
    elif platform.machine() == "riscv64":
        urls.pop()
    with open(os.path.join(HERE, 'nodejs_index.json'), 'rb') as f:
        def rewind(_):
            f.seek(0)
            return f
        argv = [__file__, '--list']
        for mirror, url in urls:
            if mirror:
                test_argv = argv + ['--mirror=' + mirror]
            else:
                test_argv = argv
            with mock.patch.object(sys, 'argv', test_argv), \
                mock.patch.object(nodeenv, 'urlopen',
                                  side_effect=rewind) as mock_urlopen:
                nodeenv.src_base_url = None
                nodeenv.main()
                mock_urlopen.assert_called_with(url)
                assert capsys.readouterr().out.startswith('0.1.14\t')


def _list_local_mirror(mirror_dir, versions, capsys):
    """
    Run `nodeenv --list` against a local directory mirror of `versions`,
    oldest first, and return what it wrote to stdout and to stderr
    """
    mirror_dir.join('index.json').write(json.dumps([
        {'version': 'v' + version, 'date': '2026-01-01', 'lts': False,
         'files': ['linux-x64', 'linux-x64-musl', 'linux-riscv64']}
        for version in reversed(versions)]))
    mirror = pathlib.Path(str(mirror_dir)).as_uri()
    argv = [__file__, '--list', '--node=latest', '--mirror=' + mirror]
    handler, = nodeenv.logger.handlers
    with mock.patch.object(sys, 'argv', argv), \
            mock.patch.object(handler, 'stream', sys.stderr):
        nodeenv.src_base_url = None
        nodeenv.main()
    return capsys.readouterr()


def test_mirror_option_local_directory(tmpdir, capsys):
    """A local directory is a valid mirror, see #193"""
    out, err = _list_local_mirror(tmpdir, ['99.0.0'], capsys)
    assert out == '99.0.0\n'
    assert err == ''


def test_list_prints_versions_to_stdout(tmpdir, capsys):
    """--list writes the versions, eight per line, to stdout only"""
    versions = ['%d.0.0' % major for major in range(1, 11)]
    out, err = _list_local_mirror(tmpdir, versions, capsys)
    assert out == ('1.0.0\t2.0.0\t3.0.0\t4.0.0\t5.0.0\t6.0.0\t7.0.0\t8.0.0\n'
                   '9.0.0\t10.0.0\n')
    assert err == ''


def test_config_strips_quotes(tmpdir):
    """Values quoted as in the README are read without the quotes, see #321"""
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\n'
             "node = '22.14.0'\n"
             'mirror = "https://example.com/mirror"\n')
    try:
        nodeenv.Config._load([str(rc)])
        assert nodeenv.Config.node == '22.14.0'
        assert nodeenv.Config.mirror == 'https://example.com/mirror'
    finally:
        nodeenv.Config.node = nodeenv.Config._default['node']
        nodeenv.Config.mirror = nodeenv.Config._default['mirror']


@pytest.mark.parametrize('mirror, expected', [
    ('https://user:p%40ss@mirror.example/nodejs',
     'https://user:p%40ss@mirror.example/nodejs'),
    ('https://user:p%%40ss@mirror.example/nodejs',
     'https://user:p%40ss@mirror.example/nodejs'),
])
def test_config_keeps_percent_signs(tmpdir, mirror, expected):
    """A % that ConfigParser can't interpolate is read as is, see #440"""
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\nmirror = %s\n' % mirror)
    try:
        nodeenv.Config._load([str(rc)])
        assert nodeenv.Config.mirror == expected
    finally:
        nodeenv.Config.mirror = nodeenv.Config._default['mirror']


@pytest.mark.parametrize('mirror, expected', [
    ('https://user:secret@mirror.example/nodejs',
     'https://user:secret@mirror.example/nodejs'),
    ('https://user:p%40ss@mirror.example/nodejs',
     'https://user:p%40ss@mirror.example/nodejs'),
    ('https://user:p%%40ss@mirror.example/nodejs',
     'https://user:p%40ss@mirror.example/nodejs'),
    ('user:secret@mirror.example/nodejs',
     'user:secret@mirror.example/nodejs'),
    ('https://user:secret@[::1]:8080/nodejs',
     'https://user:secret@[::1]:8080/nodejs'),
    ('https://mirror.example/nodejs?token=secret',
     'https://mirror.example/nodejs?token=secret'),
    ('https://user:secret@[invalid', 'https://user:secret@[invalid'),
    ('https://mirror.example/nodejs', 'https://mirror.example/nodejs'),
])
@pytest.mark.parametrize('verbose', (False, True))
def test_config_verbose_redacts_mirror(tmpdir, capsys, monkeypatch,
                                       mirror, expected, verbose):
    """Diagnostics must not expose credentials or change the loaded mirror."""
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\nnode = 22.14.0\nmirror = "%s"\n' % mirror)
    monkeypatch.setattr(nodeenv.Config, 'node', 'latest')
    monkeypatch.setattr(nodeenv.Config, 'mirror', None)
    nodeenv.Config._load([str(rc)], verbose=verbose)
    assert nodeenv.Config.mirror == expected
    assert nodeenv.Config.node == '22.14.0'
    out, err = capsys.readouterr()
    assert err == ''
    if verbose:
        assert 'mirror = <redacted>' in out
        assert 'node = 22.14.0' in out
        assert expected not in out
        assert 'secret' not in out
        assert 'p%40ss' not in out
    else:
        assert out == ''


@pytest.mark.parametrize('mirror, error', [
    ('%(bsae)s/nodejs', configparser.InterpolationMissingOptionError),
    ('%(mirror)s/nodejs', configparser.InterpolationDepthError),
    ('%(base)/nodejs', configparser.InterpolationSyntaxError),
])
def test_config_reports_bad_references(tmpdir, mirror, error):
    """A bad %(name)s reference still raises, see #456"""
    rc = tmpdir.join('nodeenvrc')
    rc.write('[DEFAULT]\nbase = https://mirror.example\n\n'
             '[nodeenv]\nmirror = %s\n' % mirror)
    try:
        with pytest.raises(error):
            nodeenv.Config._load([str(rc)])
    finally:
        nodeenv.Config.mirror = nodeenv.Config._default['mirror']


@pytest.fixture
def auth_mirror(monkeypatch):
    """
    A local mirror that serves index.json only to an authorized request.
    /moved/ redirects to /cdn/, which needs no authorization, like
    a presigned URL of a cloud storage.
    Yields its port and the paths with the Authorization headers it has seen.
    """
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            auth = self.headers.get('Authorization')
            seen.append((self.path, auth))
            if self.path.startswith('/moved/'):
                self.send_response(302)
                self.send_header('Location', '/cdn/' + self.path[7:])
                self.end_headers()
                return
            if auth is None and not self.path.startswith('/cdn/'):
                self.send_response(401)
                self.send_header('WWW-Authenticate', 'Basic realm="mirror"')
                self.end_headers()
                return
            body = (b'[{"version": "v99.0.0", "date": "2026-01-01",'
                    b' "lts": false, "files": ["linux-x64",'
                    b' "linux-x64-musl", "linux-riscv64"]}]')
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server.server_address[1], seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize('userinfo, header', [
    ('user:secret', 'Basic dXNlcjpzZWNyZXQ='),
    # me@corp.com:p/ss, a URL has room for these characters only encoded
    ('me%40corp.com:p%2Fss', 'Basic bWVAY29ycC5jb206cC9zcw=='),
])
def test_mirror_credentials_are_sent_as_basic_auth(auth_mirror, capsys,
                                                   userinfo, header):
    """user:password@ in --mirror authenticates to the mirror, see #321"""
    port, seen = auth_mirror
    mirror = 'http://%s@127.0.0.1:%d' % (userinfo, port)
    argv = [__file__, '--list', '--mirror=' + mirror]
    with mock.patch.object(sys, 'argv', argv):
        nodeenv.src_base_url = None
        nodeenv.main()
        assert capsys.readouterr().out == '99.0.0\n'

    assert set(seen) == {('/index.json', header)}


def test_config_mirror_credentials_stay_out_of_verbose_output(
        auth_mirror, tmpdir, capsys, monkeypatch):
    """Redacting diagnostics must not remove authentication from requests."""
    port, seen = auth_mirror
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\nmirror = http://user:secret@127.0.0.1:%d\n'
             % port)
    monkeypatch.setattr(nodeenv.Config, 'mirror', None)
    monkeypatch.setattr(nodeenv, 'src_base_url', None)
    monkeypatch.setattr(nodeenv, 'src_auth', None)
    monkeypatch.setattr(sys, 'argv', [
        __file__, '--list', '--verbose', '--config-file', str(rc),
    ])
    nodeenv.main()
    assert set(seen) == {('/index.json', 'Basic dXNlcjpzZWNyZXQ=')}
    out, err = capsys.readouterr()
    assert 'mirror = <redacted>' in out
    assert out.endswith('99.0.0\n')
    for secret in ('user:secret', 'secret', 'dXNlcjpzZWNyZXQ='):
        assert secret not in out + err


def test_mirror_credentials_do_not_follow_redirects(auth_mirror, capsys):
    """A redirect may lead to another host, the password stays behind"""
    port, seen = auth_mirror
    mirror = 'http://user:secret@127.0.0.1:%d/moved' % port
    argv = [__file__, '--list', '--mirror=' + mirror]
    with mock.patch.object(sys, 'argv', argv):
        nodeenv.src_base_url = None
        nodeenv.main()
        assert capsys.readouterr().out == '99.0.0\n'

    assert set(seen) == {('/moved/index.json', 'Basic dXNlcjpzZWNyZXQ='),
                         ('/cdn/index.json', None)}


def test_mirror_credentials_stay_out_of_error_messages(monkeypatch):
    """A failed download must not print the mirror's password"""
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    # a port that was free a moment ago refuses the connection
    with contextlib.closing(socket.socket()) as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    mirror = 'http://user:secret@127.0.0.1:%d' % port
    argv = [__file__, '--list', '--mirror=' + mirror]
    with mock.patch.object(sys, 'argv', argv), \
            mock.patch.object(nodeenv.logger, 'error') as m_error:
        nodeenv.src_base_url = None
        with pytest.raises(SystemExit):
            nodeenv.main()

    errors = _logged_errors(m_error)
    assert 'http://127.0.0.1:%d/index.json' % port in errors
    assert 'secret' not in errors


def test_mirror_credentials_stay_with_the_mirror():
    """The npm registry must not get the mirror's password"""
    with mock.patch.object(nodeenv, 'src_base_url',
                           'https://mirror.example.com/node'), \
            mock.patch.object(nodeenv, 'src_auth',
                              'Basic dXNlcjpzZWNyZXQ='), \
            mock.patch.object(nodeenv.urllib2, 'urlopen') as m_urlopen:
        nodeenv.urlopen('https://mirror.example.com/node/index.json')
        nodeenv.urlopen('https://registry.npmjs.org/npm/latest')

    to_mirror, to_registry = [c[0][0] for c in m_urlopen.call_args_list]
    assert to_mirror.has_header('Authorization')
    assert not to_registry.has_header('Authorization')


@pytest.mark.usefixtures('mock_index_json', 'mock_host_platform')
def test_get_latest_node_version():
    assert nodeenv.get_last_stable_node_version() == '13.5.0'


@pytest.mark.usefixtures('mock_index_json_alpha', 'mock_host_platform')
def test_get_latest_node_version_skips_prerelease():
    assert nodeenv.get_last_stable_node_version() == '13.5.0'


@pytest.mark.usefixtures('mock_index_json', 'mock_host_platform')
def test_get_lts_node_version():
    assert nodeenv.get_last_lts_node_version() == '12.14.0'


@pytest.mark.usefixtures('mock_index_json', 'mock_riscv64_platform')
def test_get_latest_node_version_riscv64():
    assert nodeenv.get_last_stable_node_version() == '13.4.0'


@pytest.mark.usefixtures('mock_index_json', 'mock_riscv64_platform')
def test_get_lts_node_version_riscv64():
    assert nodeenv.get_last_lts_node_version() == '12.13.1'


@pytest.mark.usefixtures('mock_index_json', 'mock_host_platform')
def test_get_last_node_version_writes_nothing_to_stdout(capsys):
    nodeenv.get_last_stable_node_version()
    assert capsys.readouterr().out == ''


@pytest.fixture
def no_retry_pause():
    with mock.patch('time.sleep') as mck:
        yield mck


@pytest.mark.usefixtures('no_retry_pause')
def test__download_node_file():
    """The last failure is reported, not dumped as a traceback (#324)"""
    with mock.patch.object(nodeenv, 'urlopen') as m_urlopen, \
            mock.patch.object(nodeenv.logger, 'error') as m_error:
        m_urlopen.side_effect = IncompleteRead(b'', 157)
        with pytest.raises(SystemExit):
            nodeenv._download_node_file(
                "https://dummy/nodejs.tar.gz",
                n_attempt=5
            )
        assert m_urlopen.call_count == 5

    errors = _logged_errors(m_error)
    assert 'https://dummy/nodejs.tar.gz' in errors
    assert '157 more expected' in errors


def test__download_node_file_pauses_between_attempts(no_retry_pause):
    """An attempt right after a network glitch tends to hit it again"""
    with mock.patch.object(nodeenv, 'urlopen',
                           side_effect=IncompleteRead(b'', 157)), \
            mock.patch.object(nodeenv.logger, 'error'):
        with pytest.raises(SystemExit):
            nodeenv._download_node_file('https://dummy/nodejs.tar.gz',
                                        n_attempt=3)

    # between the attempts only, nothing is left to wait for after the last
    assert no_retry_pause.call_count == 2
    assert all(c[0][0] > 0 for c in no_retry_pause.call_args_list)


@pytest.mark.usefixtures('no_retry_pause')
@pytest.mark.parametrize('error', [
    ConnectionResetError(54, 'Connection reset by peer'),
    socket.timeout('timed out'),
])
def test__download_node_file_retries_a_broken_connection(error):
    """A connection lost in the middle of the body is retried too (#324)"""
    response = mock.Mock()
    response.read.side_effect = [error, b'node archive']
    with mock.patch.object(nodeenv, 'urlopen', return_value=response):
        contents = nodeenv._download_node_file('https://dummy/nodejs.tar.gz')

    assert contents.read() == b'node archive'


def test__download_node_file_leaves_http_errors_to_the_caller():
    """install_node_wrapped() falls back to x64 on an arm64 HTTPError"""
    http_error = nodeenv.urllib2.HTTPError(
        'https://dummy/nodejs.tar.gz', 404, 'Not Found', {}, None)
    with mock.patch.object(nodeenv, 'urlopen',
                           side_effect=http_error) as m_urlopen:
        with pytest.raises(nodeenv.urllib2.HTTPError):
            nodeenv._download_node_file('https://dummy/nodejs.tar.gz')

    assert m_urlopen.call_count == 1


PROXY_VARS = ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY')


def _failing_urlopen(reason):
    return mock.patch.object(
        nodeenv.urllib2, 'urlopen',
        side_effect=nodeenv.urllib2.URLError(reason))


def _logged_errors(m_error):
    return ' '.join(str(arg) for call in m_error.call_args_list
                    for arg in call[0])


def test_urlopen_reports_the_url_it_failed_to_reach(monkeypatch):
    """A dead connection must be reported, not dumped as a traceback."""
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    with _failing_urlopen('Name or service not known'), \
            mock.patch.object(nodeenv.logger, 'error') as m_error:
        with pytest.raises(SystemExit):
            nodeenv.urlopen('https://nodejs.org/download/release/index.json')

    errors = _logged_errors(m_error)
    assert 'https://nodejs.org/download/release/index.json' in errors
    assert 'Name or service not known' in errors


def test_urlopen_reports_the_proxy_it_went_through(monkeypatch):
    """A broken proxy is the usual cause, so name it (issue #229)."""
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('https_proxy', 'https://:3128')
    with _failing_urlopen('Name or service not known'), \
            mock.patch.object(nodeenv.logger, 'error') as m_error:
        with pytest.raises(SystemExit):
            nodeenv.urlopen('https://nodejs.org/download/release/index.json')

    assert 'https_proxy=https://:3128' in _logged_errors(m_error)


@pytest.mark.parametrize('ssl_mode', ['system', 'ignore_ssl_certs',
                                      'certifi'])
def test_urlopen_gives_up_on_a_stalled_server(monkeypatch, ssl_mode):
    """A server that never answers must not hang nodeenv (#324)"""
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    if ssl_mode == 'ignore_ssl_certs':
        monkeypatch.setattr(nodeenv, 'ignore_ssl_certs', True)
    if ssl_mode == 'certifi':
        monkeypatch.setattr(nodeenv, 'certifi_context',
                            ssl.create_default_context())
    monkeypatch.setattr(nodeenv, 'download_timeout', 0.2)
    outcome = []

    def fetch(url):
        try:
            nodeenv.urlopen(url)
        except BaseException as e:
            outcome.append(e)

    # the kernel completes the handshake, but nobody reads the request
    with contextlib.closing(socket.socket()) as sock, \
            mock.patch.object(nodeenv.logger, 'error') as m_error:
        sock.bind(('127.0.0.1', 0))
        sock.listen(1)
        url = 'http://127.0.0.1:%d/index.json' % sock.getsockname()[1]
        thread = threading.Thread(target=fetch, args=(url,))
        thread.daemon = True
        thread.start()
        thread.join(5)
        assert not thread.is_alive(), 'urlopen() still waits for an answer'

    assert isinstance(outcome[0], SystemExit)
    assert 'timed out' in _logged_errors(m_error)


def test_urlopen_keeps_raising_http_errors():
    """download_node_src() falls back to x64 on an arm64 HTTPError."""
    http_error = nodeenv.urllib2.HTTPError(
        'https://dummy/nodejs.tar.gz', 404, 'Not Found', {}, None)
    with mock.patch.object(nodeenv.urllib2, 'urlopen',
                           side_effect=http_error):
        with pytest.raises(nodeenv.urllib2.HTTPError):
            nodeenv.urlopen('https://dummy/nodejs.tar.gz')


def _zip_with_node(node_version):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('node-v%s-win-x64/README.md' % node_version, 'readme')
        zf.writestr('node-v%s-win-x64/node.exe' % node_version, 'binary')
    return io.BytesIO(buf.getvalue())


def test_download_node_src_zip(tmpdir):
    """On Windows the archive is a zip, which has no extractall(filter=...)"""
    class args:
        node = '22.14.0'
        parallel_extract = True

    with mock.patch.object(nodeenv, 'is_WIN', True), \
            mock.patch.object(nodeenv, '_download_node_file',
                              return_value=_zip_with_node(args.node)):
        nodeenv.download_node_src('https://dummy/node.zip',
                                  tmpdir.strpath, args)

    node_dir = os.path.join(tmpdir.strpath, 'node-v22.14.0-win-x64')
    assert os.path.exists(os.path.join(node_dir, 'node.exe'))
    # docs are excluded from the extract list
    assert not os.path.exists(os.path.join(node_dir, 'README.md'))


def _zip_tree(node_version, n_files, dir_entries=True):
    """
    A zip shaped like the node.js Windows archive: nested directories,
    many files in one directory and the docs that are not extracted.
    Return the archive and the content of each file it should extract.
    """
    top = 'node-v%s-win-x64/' % node_version
    lib = top + 'node_modules/npm/lib/'
    files = {top + 'node.exe': b'binary'}
    for i in range(n_files - 1):
        files[lib + 'f%03d.js' % i] = b'file %d' % i
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        if dir_entries:
            for name in (top, top + 'node_modules/', top + 'node_modules/npm/',
                         lib, top + 'node_modules/npm/empty/'):
                zf.writestr(name, '')
        for name in ('README.md', 'CHANGELOG.md', 'LICENSE'):
            zf.writestr(top + name, 'doc')
        for name, data in files.items():
            zf.writestr(name, data)
    return io.BytesIO(buf.getvalue()), files


def _extracted_tree(root):
    """Map each file under root, as a `/`-separated path, to its content"""
    tree = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for filename in filenames:
            path = os.path.join(dirpath, filename)
            with open(path, 'rb') as f:
                tree[os.path.relpath(path, root).replace(os.sep, '/')] = \
                    f.read()
    return tree


def _on_zip_file(callback):
    """
    Patch ZipFile.extract to call callback(name, path) before it extracts
    a file; directories are extracted as is.
    """
    extract = zipfile.ZipFile.extract

    def wrapper(self, member, path=None, pwd=None):
        name = getattr(member, 'filename', member)
        if not name.endswith('/'):
            callback(name, path)
        return extract(self, member, path, pwd)
    return mock.patch.object(zipfile.ZipFile, 'extract', wrapper)


def _download_zip(tmpdir, archive, parallel_extract=True):
    class args:
        node = '22.14.0'

    args.parallel_extract = parallel_extract
    with mock.patch.object(nodeenv, 'is_WIN', True), \
            mock.patch.object(nodeenv, '_download_node_file',
                              return_value=archive):
        nodeenv.download_node_src('https://dummy/node.zip',
                                  tmpdir.strpath, args)


@pytest.mark.parametrize('dir_entries', [True, False],
                         ids=['dir-entries', 'no-dir-entries'])
def test_download_node_src_zip_tree(tmpdir, dir_entries):
    """Every file of the zip is extracted, except the top-level docs #366"""
    archive, files = _zip_tree('22.14.0', 100, dir_entries)
    _download_zip(tmpdir, archive)

    assert _extracted_tree(tmpdir.strpath) == files
    empty = os.path.join(tmpdir.strpath, 'node-v22.14.0-win-x64',
                         'node_modules', 'npm', 'empty')
    assert os.path.isdir(empty) == dir_entries


def test_download_node_src_zip_parallel_extract_off(tmpdir):
    """--no-parallel-extract extracts the zip as before, one by one #366"""
    archive, files = _zip_tree('22.14.0', 100)
    with mock.patch.object(nodeenv, '_extract_zip') as extract_zip:
        _download_zip(tmpdir, archive, parallel_extract=False)

    extract_zip.assert_not_called()
    assert _extracted_tree(tmpdir.strpath) == files


def test_download_node_src_zip_extract_workers_at_once(tmpdir):
    """
    The zip files are extracted extract_workers at a time and never more,
    each into a directory that already exists #366
    """
    workers = nodeenv.extract_workers
    assert workers == 32
    archive, files = _zip_tree('22.14.0', 2 * workers, dir_entries=False)
    # lets files through only when extract_workers of them run at once
    barrier = threading.Barrier(workers, timeout=10)
    lock = threading.Lock()
    running = []
    most_running = [0]
    no_parent = []

    def on_file(name, path):
        if not os.path.isdir(os.path.dirname(os.path.join(path, name))):
            no_parent.append(name)
        with lock:
            running.append(name)
            most_running[0] = max(most_running[0], len(running))
        barrier.wait()
        # stay running, so that a file over the limit would be counted
        time.sleep(0.05)
        with lock:
            running.remove(name)

    with _on_zip_file(on_file):
        _download_zip(tmpdir, archive)

    assert most_running[0] == workers
    assert no_parent == []
    assert _extracted_tree(tmpdir.strpath) == files


def test_download_node_src_zip_stops_on_error(tmpdir):
    """
    A file that fails to extract fails the download, and the files that
    have not started yet are not extracted #366
    """
    archive, _files = _zip_tree('22.14.0', 300)
    lock = threading.Lock()
    started = []

    def on_file(name, path):
        with lock:
            started.append(name)
            first = len(started) == 1
        if first:
            raise OSError('cannot write %s' % name)
        time.sleep(0.5)

    with _on_zip_file(on_file), pytest.raises(OSError, match='cannot write'):
        _download_zip(tmpdir, archive)

    assert len(started) <= 2 * nodeenv.extract_workers


def test_download_node_src_zip_stops_on_interrupt(tmpdir):
    """
    Ctrl+C stops the extraction without waiting for the files that have
    not started yet #366
    """
    archive, _files = _zip_tree('22.14.0', 300)
    lock = threading.Lock()
    started = []

    def on_file(name, path):
        with lock:
            started.append(name)
            first = len(started) == 1
        if first:
            # like Ctrl+C on Windows before Python 3.14, this does not
            # wake up the main thread blocked on a lock
            threading.Timer(0.1, _thread.interrupt_main).start()
        time.sleep(0.5)

    with _on_zip_file(on_file), pytest.raises(KeyboardInterrupt):
        _download_zip(tmpdir, archive)

    assert len(started) <= 2 * nodeenv.extract_workers


def test_download_node_src_tar_keeps_data_filter(tmpdir):
    """The tar path must keep filter='data' (CVE-2007-4559 protection)"""
    class args:
        node = '22.14.0'

    archive = mock.MagicMock()
    archive.__enter__.return_value = archive
    archive.getmembers.return_value = []
    with mock.patch.object(nodeenv, 'is_WIN', False), \
            mock.patch.object(nodeenv, 'is_CYGWIN', False), \
            mock.patch.object(nodeenv, 'tarfile_open', return_value=archive), \
            mock.patch.object(nodeenv, '_download_node_file',
                              return_value=io.BytesIO(b'')):
        nodeenv.download_node_src('https://dummy/node.tar.gz',
                                  tmpdir.strpath, args)

    if sys.version_info >= (3, 12):
        archive.extractall.assert_called_once_with(
            tmpdir.strpath, [], filter="data")
    else:
        archive.extractall.assert_called_once_with(tmpdir.strpath, [])


@pytest.mark.skipif(nodeenv.is_WIN, reason='symlinks need privileges on win32')
def test_copytree_keeps_existing_symlink(tmpdir):
    """
    Copying node over an environment that already has its links doesn't
    fail on them.  bin/ exists in both, so copytree goes down into it as
    it does for a prebuilt node copied into an existing environment.
    https://github.com/ekalinin/nodeenv/issues/189
    """
    target = '../lib/node_modules/npm/bin/npm-cli.js'
    for tree in ('src', 'dst'):
        bin_dir = tmpdir.join(tree, 'bin').ensure(dir=True)
        os.symlink(target, bin_dir.join('npm').strpath)

    nodeenv.copytree(tmpdir.join('src').strpath,
                     tmpdir.join('dst').strpath, True)

    assert os.readlink(tmpdir.join('dst', 'bin', 'npm').strpath) == target


@pytest.mark.parametrize(
    'dirname',
    (
        'proj[1]',
        pytest.param('proj*', marks=pytest.mark.skipif(
            nodeenv.is_WIN, reason='* is not a valid Windows filename')),
        pytest.param('proj?', marks=pytest.mark.skipif(
            nodeenv.is_WIN, reason='? is not a valid Windows filename')),
    ),
)
def test_copy_node_from_prebuilt_literal_path(tmpdir, monkeypatch, dirname):
    monkeypatch.setattr(nodeenv, 'is_WIN', False)
    monkeypatch.setattr(nodeenv, 'is_CYGWIN', False)
    env_dir = tmpdir.join(dirname, 'env').ensure(dir=True)
    src_dir = env_dir.join('src').ensure(dir=True)
    archive = 'node-v18.0.0-test-platform'
    source = src_dir.join(archive, 'bin', 'node').ensure()
    source.write('literal source')
    env_dir.join('keep.txt').write('keep this file')
    decoy = tmpdir.join('proj1', 'env', 'src', archive, 'bin', 'node').ensure()
    decoy.write('neighbor source')

    nodeenv.copy_node_from_prebuilt(env_dir.strpath, src_dir.strpath, '18.0.0')

    assert env_dir.join('bin', 'node').read() == 'literal source'
    assert env_dir.join('keep.txt').read() == 'keep this file'
    assert source.read() == 'literal source'
    assert decoy.read() == 'neighbor source'


def test_copy_node_from_prebuilt_literal_version(tmp_path, monkeypatch):
    monkeypatch.setattr(nodeenv, 'is_WIN', False)
    monkeypatch.setattr(nodeenv, 'is_CYGWIN', False)
    version = '18.0.0+build[1]'
    env_dir = tmp_path / 'env'
    env_dir.mkdir()
    src_dir = tmp_path / 'src'
    archive = src_dir / ('node-v%s-linux-x64' % version)
    neighbor = src_dir / 'node-v18.0.0+build1-linux-x64'
    for directory, contents in (
            (archive, 'literal version'),
            (neighbor, 'neighbor version')):
        directory.mkdir(parents=True)
        (directory / 'payload').write_text(contents, encoding='utf-8')

    nodeenv.copy_node_from_prebuilt(str(env_dir), str(src_dir), version)

    assert (env_dir / 'payload').read_text() == 'literal version'
    assert (archive / 'payload').read_text() == 'literal version'
    assert (neighbor / 'payload').read_text() == 'neighbor version'


def test_parse_version():
    assert nodeenv.parse_version("v21.7") == (21, 7)
    assert nodeenv.parse_version("v21.7.3") == (21, 7, 3)
    assert nodeenv.parse_version("v21.7.3+0-b20240228T18452699") == (21, 7, 3)
    assert nodeenv.parse_version("v27.0.0-alpha.0.0.0") == (27, 0, 0)


def test_pad_version():
    assert nodeenv._pad_version((4,)) == (4, 0, 0)
    assert nodeenv._pad_version((4, 3)) == (4, 3, 0)
    assert nodeenv._pad_version((4, 3, 1)) == (4, 3, 1)


@pytest.mark.parametrize(
    ('spec', 'expected'),
    (
        ('22', [[('>=', (22, 0, 0)), ('<', (23, 0, 0))]]),
        ('21.7', [[('>=', (21, 7, 0)), ('<', (21, 8, 0))]]),
        ('4.x', [[('>=', (4, 0, 0)), ('<', (5, 0, 0))]]),
        ('4.*', [[('>=', (4, 0, 0)), ('<', (5, 0, 0))]]),
        ('*', [[]]),
        ('^4.3.1', [[('>=', (4, 3, 1)), ('<', (5, 0, 0))]]),
        ('^0.4.3', [[('>=', (0, 4, 3)), ('<', (0, 5, 0))]]),
        ('^0.0.3', [[('>=', (0, 0, 3)), ('<', (0, 0, 4))]]),
        ('^0.x', [[('>=', (0, 0, 0)), ('<', (1, 0, 0))]]),
        ('^0.0.x', [[('>=', (0, 0, 0)), ('<', (0, 1, 0))]]),
        ('~4.3.1', [[('>=', (4, 3, 1)), ('<', (4, 4, 0))]]),
        ('~4.3', [[('>=', (4, 3, 0)), ('<', (4, 4, 0))]]),
        ('~4', [[('>=', (4, 0, 0)), ('<', (5, 0, 0))]]),
        ('>=20.0.0', [[('>=', (20, 0, 0))]]),
        ('>=20', [[('>=', (20, 0, 0))]]),
        ('<21.0.0', [[('<', (21, 0, 0))]]),
        ('>4.3', [[('>=', (4, 4, 0))]]),
        ('>4', [[('>=', (5, 0, 0))]]),
        ('<=4.3', [[('<', (4, 4, 0))]]),
        ('<=4.3.1', [[('<=', (4, 3, 1))]]),
        ('=22.11.0', [[('>=', (22, 11, 0)), ('<=', (22, 11, 0))]]),
        ('>=20 <22', [[('>=', (20, 0, 0)), ('<', (22, 0, 0))]]),
        ('>= 20 < 22', [[('>=', (20, 0, 0)), ('<', (22, 0, 0))]]),
        ('>= v10 < v12', [[('>=', (10, 0, 0)), ('<', (12, 0, 0))]]),
        ('^ 4.3.1', [[('>=', (4, 3, 1)), ('<', (5, 0, 0))]]),
        ('4 - 6', [[('>=', (4, 0, 0)), ('<', (7, 0, 0))]]),
        ('4.3.1 - 6.2.0', [[('>=', (4, 3, 1)), ('<=', (6, 2, 0))]]),
        (
            '8 || 10',
            [
                [('>=', (8, 0, 0)), ('<', (9, 0, 0))],
                [('>=', (10, 0, 0)), ('<', (11, 0, 0))],
            ],
        ),
        ('>*', [[('<', (0, 0, 0))]]),
        ('<x', [[('<', (0, 0, 0))]]),
        ('<*.*.*', [[('<', (0, 0, 0))]]),
        (
            '>* || 16.x',
            [[('<', (0, 0, 0))], [('>=', (16, 0, 0)), ('<', (17, 0, 0))]],
        ),
        ('>=*', [[]]),
        ('<=x', [[]]),
        ('^*', [[]]),
        ('~x', [[]]),
        (
            '8 || >= 10',
            [
                [('>=', (8, 0, 0)), ('<', (9, 0, 0))],
                [('>=', (10, 0, 0))],
            ],
        ),
        (
            '8||>= 10',
            [
                [('>=', (8, 0, 0)), ('<', (9, 0, 0))],
                [('>=', (10, 0, 0))],
            ],
        ),
    ),
)
def test_parse_node_range(spec, expected):
    assert nodeenv.parse_node_range(spec) == expected


@pytest.mark.parametrize(
    'spec',
    (
        '', 'abc', 'system', 'latest', 'lts', '1.2.3.4', '>=', 'v', '4-6',
        '4 - 6 - 8', '>=20 <abc', '23.0.0-nightly20240101abcdef',
        '> = 20', '>= = 20',
    ),
)
def test_parse_node_range_invalid(spec):
    assert nodeenv.parse_node_range(spec) is None


@pytest.mark.parametrize(
    ('spec', 'expected'),
    (
        ('22.11.0', True),
        ('v22.11.0', True),
        ('0.10.48', True),
        ('21.7.3+0-b20240228T18452699', True),
        ('22', False),
        ('22.11', False),
        ('^22.11.0', False),
        ('latest', False),
        ('system', False),
        ('23.0.0-nightly20240101abcdef', False),
    ),
)
def test_is_exact_version(spec, expected):
    assert nodeenv._is_exact_version(spec) is expected


@pytest.mark.parametrize(
    ('spec', 'version', 'expected'),
    (
        ('^4.3.1', (4, 3, 1), True),
        ('^4.3.1', (4, 9, 1), True),
        ('^4.3.1', (4, 3, 0), False),
        ('^4.3.1', (5, 0, 0), False),
        ('~4.3.1', (4, 3, 9), True),
        ('~4.3.1', (4, 4, 0), False),
        ('4.x', (4, 0, 0), True),
        ('4.x', (3, 9, 9), False),
        ('*', (0, 1, 14), True),
        ('>=20 <22', (21, 5, 0), True),
        ('>=20 <22', (22, 0, 0), False),
        ('>=20 <22', (19, 9, 9), False),
        ('8 || 10', (8, 1, 0), True),
        ('8 || 10', (10, 1, 0), True),
        ('8 || 10', (9, 1, 0), False),
        ('4 - 6', (6, 17, 1), True),
        ('4 - 6', (7, 0, 0), False),
        ('4.3.1 - 6.2.0', (6, 2, 0), True),
        ('4.3.1 - 6.2.0', (6, 2, 1), False),
        ('>4.3', (4, 4, 0), True),
        ('>4.3', (4, 3, 9), False),
        ('22', (22, 0, 0), True),
        # a two-part version tuple is padded before comparing
        ('~4.3', (4, 3), True),
        ('>*', (13, 5, 0), False),
        ('<x', (0, 1, 14), False),
        ('>* || 16.x', (13, 5, 0), False),
        ('>* || 16.x', (16, 20, 2), True),
        ('>=*', (13, 5, 0), True),
    ),
)
def test_match_node_range(spec, version, expected):
    ranges = nodeenv.parse_node_range(spec)
    assert nodeenv.match_node_range(version, ranges) is expected


@pytest.mark.usefixtures('mock_index_json', 'mock_host_platform')
@pytest.mark.parametrize(
    ('spec', 'expected'),
    (
        ('4.x', '4.9.1'),
        ('^4.3.1', '4.9.1'),
        ('~4.3.1', '4.3.2'),
        ('>=10 <12', '11.15.0'),
        ('0.10', '0.10.48'),
        ('^0.4.3', '0.4.12'),
        ('8 || 10', '10.18.0'),
        ('4 - 6', '6.17.1'),
        ('>4.3', '13.5.0'),
        ('*', '13.5.0'),
        ('>* || 10', '10.18.0'),
        ('<x || 8', '8.17.0'),
        ('>=*', '13.5.0'),
    ),
)
def test_resolve_node_version(spec, expected):
    assert nodeenv.resolve_node_version(spec) == expected


@pytest.mark.usefixtures('mock_index_json_alpha', 'mock_host_platform')
def test_resolve_node_version_skips_prerelease():
    assert nodeenv.resolve_node_version('*') == '13.5.0'


@pytest.mark.usefixtures('mock_index_json', 'mock_host_platform')
def test_resolve_node_version_no_match():
    # the fixture index has no 0.0.x releases
    with pytest.raises(SystemExit) as excinfo:
        nodeenv.resolve_node_version('^0.0.3')
    assert excinfo.value.code == 1


@pytest.mark.usefixtures('mock_index_json', 'mock_host_platform')
@pytest.mark.parametrize('spec', ('>*', '<x', '>X.x', '>* || 16.x'))
def test_resolve_node_version_strict_wildcard_matches_nothing(spec):
    with mock.patch.object(nodeenv.logger, 'error') as m_error:
        with pytest.raises(SystemExit) as excinfo:
            nodeenv.resolve_node_version(spec)
    assert excinfo.value.code == 1
    assert _logged_errors(m_error) == (
        "No available node.js version matches '%s'" % spec)


@pytest.mark.parametrize('spec', ('abc', '23.0.0-nightly20240101abcdef'))
def test_resolve_node_version_passes_through_non_ranges(spec):
    # no index fixture: a non-range must not hit the network at all
    with mock.patch.object(nodeenv, 'urlopen') as mck:
        assert nodeenv.resolve_node_version(spec) == spec
    assert mck.call_count == 0


@pytest.mark.usefixtures('mock_index_json', 'mock_musl_platform')
def test_resolve_node_version_skips_versions_without_platform_build():
    # no release in the fixture index ships a linux-x64-musl build
    with pytest.raises(SystemExit) as excinfo:
        nodeenv.resolve_node_version('4.x')
    assert excinfo.value.code == 1


@pytest.mark.usefixtures('mock_host_platform')
def test_has_platform_build_without_special_platform():
    assert nodeenv._has_platform_build({'files': []}) is True


@pytest.mark.usefixtures('mock_musl_platform')
def test_has_platform_build_musl():
    assert nodeenv._has_platform_build({'files': []}) is False
    assert nodeenv._has_platform_build(
        {'files': ['linux-x64-musl']}) is True


@pytest.mark.usefixtures('mock_riscv64_platform')
def test_has_platform_build_riscv64():
    assert nodeenv._has_platform_build({'files': []}) is False
    assert nodeenv._has_platform_build({'files': ['linux-riscv64']}) is True


@pytest.mark.parametrize(
    ('host_gnu_type', 'expected'),
    (
        # the vendor field depends on how python itself was configured
        ('x86_64-pc-linux-musl', True),
        ('x86_64-unknown-linux-musl', True),
        ('x86_64-alpine-linux-musl', True),   # alpine's own python, see #290
        ('x86_64-pc-linux-gnu', False),
        ('aarch64-alpine-linux-musl', False),
        ('', False),
        (None, False),
    ),
)
def test_is_x86_64_musl(host_gnu_type, expected):
    with mock.patch.object(nodeenv.sysconfig, 'get_config_var',
                           return_value=host_gnu_type):
        assert nodeenv.is_x86_64_musl() is expected


def _run_main_resolving(argv):
    """
    Run main() far enough to resolve args.node, then stop
    """
    with mock.patch.object(sys, 'argv', ['nodeenv'] + argv):
        with mock.patch.object(
                nodeenv, 'create_environment') as create_environment:
            nodeenv.main()
    assert create_environment.call_count == 1
    return create_environment.call_args[0][1].node


@pytest.mark.usefixtures('mock_index_json', 'mock_host_platform')
@pytest.mark.parametrize(
    ('spec', 'expected'),
    (('4.x', '4.9.1'), ('>= 10 < 12', '11.15.0')),
)
def test_main_resolves_range(spec, expected):
    assert _run_main_resolving(['--node', spec, 'env']) == expected


@pytest.mark.usefixtures('mock_host_platform')
def test_main_keeps_exact_version_without_network():
    with mock.patch.object(nodeenv, 'urlopen') as mck:
        assert _run_main_resolving(['--node', '22.11.0', 'env']) == '22.11.0'
    assert mck.call_count == 0


@pytest.mark.usefixtures('mock_host_platform')
def test_main_keeps_unparseable_version_without_network():
    version = '23.0.0-nightly20240101abcdef'
    with mock.patch.object(nodeenv, 'urlopen') as mck:
        assert _run_main_resolving(['--node', version, 'env']) == version
    assert mck.call_count == 0


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_main_keeps_system_without_network():
    with mock.patch.object(nodeenv, 'urlopen') as mck:
        assert _run_main_resolving(['--node', 'system', 'env']) == 'system'
    assert mck.call_count == 0


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_find_system_node_prefers_nodejs():
    def fake_which(cmd, path=None):
        return {'nodejs': '/usr/bin/nodejs', 'node': '/usr/bin/node'}[cmd]

    with mock.patch('shutil.which', side_effect=fake_which):
        assert nodeenv.find_system_node('/env/bin') == '/usr/bin/nodejs'


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_find_system_node_falls_back_to_node():
    def fake_which(cmd, path=None):
        return {'nodejs': None, 'node': '/usr/bin/node'}[cmd]

    with mock.patch('shutil.which', side_effect=fake_which):
        assert nodeenv.find_system_node('/env/bin') == '/usr/bin/node'


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_find_system_node_not_found():
    with mock.patch('shutil.which', return_value=None):
        assert nodeenv.find_system_node('/env/bin') is None


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_find_system_node_skips_env_bin_dir():
    with mock.patch.dict(os.environ, {'PATH': '/env/bin:/usr/bin'}), \
         mock.patch('shutil.which', return_value='/usr/bin/node') as m_which:
        nodeenv.find_system_node('/env/bin')

    assert m_which.call_args[1]['path'] == '/usr/bin'


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_find_system_node_without_env_bin_dir_keeps_path():
    with mock.patch.dict(os.environ, {'PATH': '/env/bin:/usr/bin'}), \
         mock.patch('shutil.which', return_value='/usr/bin/node') as m_which:
        assert nodeenv.find_system_node() == '/usr/bin/node'

    assert m_which.call_args[1]['path'] == '/env/bin:/usr/bin'


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_node_version_from_args_system_uses_found_executable():
    args = mock.Mock(node='system')
    with mock.patch.object(nodeenv, 'find_system_node',
                           return_value='/usr/bin/nodejs'), \
         mock.patch.object(nodeenv.subprocess, 'Popen') as m_popen:
        m_popen.return_value.communicate.return_value = (b'v22.11.0\n', b'')
        assert nodeenv.node_version_from_args(args) == (22, 11, 0)

    assert m_popen.call_args[0][0] == ['/usr/bin/nodejs', '--version']


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_node_version_from_args_system_falls_back_to_node():
    args = mock.Mock(node='system')
    with mock.patch.object(nodeenv, 'find_system_node', return_value=None), \
         mock.patch.object(nodeenv.subprocess, 'Popen') as m_popen:
        m_popen.return_value.communicate.return_value = (b'v22.11.0\n', b'')
        nodeenv.node_version_from_args(args)

    assert m_popen.call_args[0][0] == ['node', '--version']


def test_prefer_system_default():
    assert nodeenv.Config._default['prefer_system'] is False


def test_prefer_system_is_configurable(tmpdir):
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\nprefer_system = true\n')
    try:
        nodeenv.Config._load([str(rc)])
        assert nodeenv.Config.prefer_system is True
    finally:
        nodeenv.Config.prefer_system = False


def test_parse_args_prefer_system():
    with mock.patch.object(
            sys, 'argv', ['nodeenv', '--prefer-system', 'env']):
        assert nodeenv.parse_args().prefer_system is True
    with mock.patch.object(sys, 'argv', ['nodeenv', 'env']):
        assert nodeenv.parse_args().prefer_system is False


def test_parse_args_python_virtualenv():
    with mock.patch.object(sys, 'argv', ['nodeenv', '-p']):
        assert nodeenv.parse_args().python_virtualenv is True
    with mock.patch.object(sys, 'argv', ['nodeenv', '-p', 'venv']):
        assert nodeenv.parse_args().python_virtualenv == 'venv'
    with mock.patch.object(
            sys, 'argv', ['nodeenv', '--python-virtualenv=venv']):
        assert nodeenv.parse_args().python_virtualenv == 'venv'
    with mock.patch.object(sys, 'argv', ['nodeenv', 'env']):
        assert nodeenv.parse_args().python_virtualenv is False


def test_isolate_npm_default():
    assert nodeenv.Config._default['isolate_npm'] is False


def test_isolate_npm_is_configurable(tmpdir):
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\nisolate_npm = true\n')
    try:
        nodeenv.Config._load([str(rc)])
        assert nodeenv.Config.isolate_npm is True
    finally:
        nodeenv.Config.isolate_npm = False


def test_parse_args_isolate_npm():
    with mock.patch.object(
            sys, 'argv', ['nodeenv', '--isolate-npm', 'env']):
        assert nodeenv.parse_args().isolate_npm is True
    with mock.patch.object(sys, 'argv', ['nodeenv', 'env']):
        assert nodeenv.parse_args().isolate_npm is False


def test_clean_src_default():
    assert nodeenv.Config._default['clean_src'] is True


def test_clean_src_is_configurable(tmpdir):
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\nclean_src = false\n')
    try:
        nodeenv.Config._load([str(rc)])
        assert nodeenv.Config.clean_src is False
    finally:
        nodeenv.Config.clean_src = True


def test_parse_args_clean_src():
    with mock.patch.object(sys, 'argv', ['nodeenv', 'env']):
        assert nodeenv.parse_args().clean_src is True
    # still accepted, pre-commit passes it explicitly
    with mock.patch.object(sys, 'argv', ['nodeenv', '-c', 'env']):
        assert nodeenv.parse_args().clean_src is True
    with mock.patch.object(sys, 'argv', ['nodeenv', '--no-clean-src', 'env']):
        assert nodeenv.parse_args().clean_src is False


def test_parallel_extract_default():
    assert nodeenv.Config._default['parallel_extract'] is True


def test_parallel_extract_is_configurable(tmpdir):
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\nparallel_extract = false\n')
    try:
        nodeenv.Config._load([str(rc)])
        assert nodeenv.Config.parallel_extract is False
    finally:
        nodeenv.Config.parallel_extract = True


def test_parse_args_parallel_extract():
    with mock.patch.object(sys, 'argv', ['nodeenv', 'env']):
        assert nodeenv.parse_args().parallel_extract is True
    with mock.patch.object(
            sys, 'argv', ['nodeenv', '--no-parallel-extract', 'env']):
        assert nodeenv.parse_args().parallel_extract is False
    # the flag turns it back on over the config
    with mock.patch.object(nodeenv.Config, 'parallel_extract', False):
        with mock.patch.object(sys, 'argv', ['nodeenv', 'env']):
            assert nodeenv.parse_args().parallel_extract is False
        with mock.patch.object(
                sys, 'argv', ['nodeenv', '--parallel-extract', 'env']):
            assert nodeenv.parse_args().parallel_extract is True


def test_env_dir_default():
    assert nodeenv.Config._default['env_dir'] is None


@pytest.mark.parametrize('value, expected', [
    ('/opt/node', '/opt/node'),
    ('"/opt/my node"', '/opt/my node'),
    ('~/node', '~/node'),
    ('', ''),
])
def test_env_dir_is_configurable(tmpdir, value, expected):
    """DEST_DIR is read from env_dir in the config as is, see #377"""
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\nenv_dir = %s\n' % value)
    try:
        nodeenv.Config._load([str(rc)])
        assert nodeenv.Config.env_dir == expected
    finally:
        nodeenv.Config.env_dir = None


def test_parse_args_env_dir(tmpdir):
    venv = str(tmpdir.mkdir('venv'))
    with mock.patch.object(nodeenv.Config, 'env_dir', '/opt/node'):
        with mock.patch.object(sys, 'argv', ['nodeenv']):
            assert nodeenv.parse_args().env_dir == '/opt/node'
        # DEST_DIR and -p win over the config
        with mock.patch.object(sys, 'argv', ['nodeenv', './my-env']):
            assert nodeenv.parse_args().env_dir == './my-env'
        with mock.patch.object(sys, 'argv', ['nodeenv', '-p', venv]):
            assert nodeenv.get_env_dir(nodeenv.parse_args()) == venv
        with mock.patch.object(sys, 'argv', ['nodeenv', '-p']), \
                mock.patch.dict(os.environ, {'VIRTUAL_ENV': venv}):
            assert nodeenv.get_env_dir(nodeenv.parse_args()) == venv
    # an empty value is the same as no env_dir
    with mock.patch.object(nodeenv.Config, 'env_dir', ''):
        with mock.patch.object(sys, 'argv', ['nodeenv']):
            with pytest.raises(SystemExit):
                nodeenv.parse_args()


def test_parse_args_without_dest_dir(capsys):
    with mock.patch.object(sys, 'argv', ['nodeenv']):
        with pytest.raises(SystemExit):
            nodeenv.parse_args()
    err = capsys.readouterr().err
    assert 'You must provide a DEST_DIR' in err
    assert 'env_dir' in err


@pytest.mark.usefixtures('mock_host_platform')
def test_main_env_dir_from_config(tmpdir):
    env_dir = str(tmpdir.join('env'))
    rc = tmpdir.join('nodeenvrc')
    rc.write('[nodeenv]\nenv_dir = %s\n' % env_dir)
    argv = ['nodeenv', '-C', str(rc), '--node', '22.11.0']
    try:
        with mock.patch.object(sys, 'argv', argv), \
                mock.patch.object(nodeenv, 'create_environment') as create:
            nodeenv.main()
        assert create.call_args[0][0] == env_dir
        with mock.patch.object(sys, 'argv', argv + ['--update']), \
                mock.patch.object(nodeenv, 'install_packages') as install:
            nodeenv.main()
        assert install.call_args[0][0] == env_dir
    finally:
        nodeenv.Config.env_dir = None


def _run_create_environment(tmpdir, extra):
    """
    Run create_environment() in tmpdir without installing anything
    """
    argv = ['nodeenv', '--node', '26.9.0', '-p'] + extra
    with mock.patch.object(sys, 'argv', argv):
        args = nodeenv.parse_args()
    with mock.patch.object(nodeenv, 'install_node'), \
            mock.patch.object(nodeenv, 'install_activate'), \
            mock.patch.object(nodeenv, 'set_predeactivate_hook'):
        nodeenv.create_environment(str(tmpdir), args)


def test_create_environment_cleans_src_by_default(tmpdir):
    _run_create_environment(tmpdir, [])
    assert not tmpdir.join('src').check()


def test_create_environment_keeps_src_when_asked(tmpdir):
    _run_create_environment(tmpdir, ['--no-clean-src'])
    assert tmpdir.join('src').check(dir=True)


def test_parse_args_requirements_can_be_repeated():
    argv = ['nodeenv', '-r', 'a.txt', '-r', 'b.txt', 'env']
    with mock.patch.object(sys, 'argv', argv):
        args = nodeenv.parse_args()
    assert args.requirements == ['a.txt', 'b.txt']
    assert args.local_requirements == []


def test_parse_args_local_requirements():
    argv = ['nodeenv', '--local-requirements', 'loc.txt', 'env']
    with mock.patch.object(sys, 'argv', argv):
        args = nodeenv.parse_args()
    assert args.requirements == []
    assert args.local_requirements == ['loc.txt']


def _install_packages_commands(tmpdir, files):
    """
    Run install_packages() with callit() mocked and return the shell
    commands it would have run
    """
    argv = ['nodeenv']
    for flag, name, content in files:
        tmpdir.join(name).write(content)
        argv += [flag, str(tmpdir.join(name))]
    argv.append('env')
    with mock.patch.object(sys, 'argv', argv):
        args = nodeenv.parse_args()
    with mock.patch.object(nodeenv, 'callit') as m_callit:
        nodeenv.install_packages(str(tmpdir), args)
    return [call[1]['cmd'][0] for call in m_callit.call_args_list]


def test_install_packages_installs_requirements_globally(tmpdir):
    cmds = _install_packages_commands(tmpdir, [
        ('-r', 'first.txt', 'express@2.2.2\n'),
        ('-r', 'second.txt', 'jade@0.10.4\n'),
    ])
    assert len(cmds) == 2
    assert cmds[0].endswith(' && npm install -g express@2.2.2')
    assert cmds[1].endswith(' && npm install -g jade@0.10.4')


def test_install_packages_installs_local_requirements_without_g(tmpdir):
    cmds = _install_packages_commands(tmpdir, [
        ('--local-requirements', 'local.txt', 'mime@1.2.1\n'),
        ('-r', 'global.txt', 'express@2.2.2\n'),
    ])
    assert len(cmds) == 2
    assert cmds[0].endswith(' && npm install -g express@2.2.2')
    assert cmds[1].endswith(' && npm install mime@1.2.1')


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
@pytest.mark.usefixtures('mock_host_platform')
def test_main_prefer_system_uses_system_node(cap_logging_info):
    with mock.patch('shutil.which', return_value='/usr/bin/node'), \
         mock.patch.object(nodeenv, 'urlopen') as m_urlopen:
        assert _run_main_resolving(['--prefer-system', 'env']) == 'system'
    assert m_urlopen.call_count == 0
    cap_logging_info.assert_any_call(' * Using system node: /usr/bin/node')


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
@pytest.mark.usefixtures('mock_host_platform')
def test_main_prefer_system_installs_when_missing(cap_logging_info):
    with mock.patch('shutil.which', return_value=None), \
         mock.patch.object(nodeenv, 'urlopen') as m_urlopen:
        assert _run_main_resolving(
            ['--prefer-system', '--node', '22.11.0', 'env']) == '22.11.0'
    assert m_urlopen.call_count == 0
    cap_logging_info.assert_any_call(
        ' * System node not found, installing 22.11.0')


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
@pytest.mark.usefixtures('mock_index_json', 'mock_host_platform')
def test_main_prefer_system_resolves_range_when_missing():
    with mock.patch('shutil.which', return_value=None):
        assert _run_main_resolving(
            ['--prefer-system', '--node', '4.x', 'env']) == '4.9.1'


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_main_prefer_system_keeps_explicit_system():
    with mock.patch('shutil.which', return_value=None), \
         mock.patch.object(nodeenv, 'urlopen') as m_urlopen:
        assert _run_main_resolving(
            ['--prefer-system', '--node', 'system', 'env']) == 'system'
    assert m_urlopen.call_count == 0


@pytest.mark.usefixtures('mock_host_platform')
def test_main_prefer_system_ignored_on_windows():
    with mock.patch.object(nodeenv, 'is_WIN', True), \
         mock.patch('shutil.which', return_value='/usr/bin/node'), \
         mock.patch.object(nodeenv, 'urlopen') as m_urlopen, \
         mock.patch.object(nodeenv.logger, 'warning') as m_warning:
        assert _run_main_resolving(
            ['--prefer-system', '--node', '22.11.0', 'env']) == '22.11.0'
    assert m_urlopen.call_count == 0
    assert '--prefer-system is not supported on win32' in \
        m_warning.call_args[0][0]


@pytest.mark.usefixtures('mock_host_platform')
def test_main_isolate_npm_ignored_on_windows():
    with mock.patch.object(nodeenv, 'is_WIN', True), \
         mock.patch.object(nodeenv, 'urlopen') as m_urlopen, \
         mock.patch.object(nodeenv.logger, 'warning') as m_warning:
        assert _run_main_resolving(
            ['--isolate-npm', '--node', '22.11.0', 'env']) == '22.11.0'
    assert m_urlopen.call_count == 0
    assert '--isolate-npm is not supported on win32' in \
        m_warning.call_args[0][0]


@pytest.mark.usefixtures('mock_host_platform')
def test_main_isolate_npm_silent_on_posix():
    with mock.patch.object(nodeenv, 'is_WIN', False), \
         mock.patch.object(nodeenv, 'urlopen') as m_urlopen, \
         mock.patch.object(nodeenv.logger, 'warning') as m_warning:
        assert _run_main_resolving(
            ['--isolate-npm', '--node', '22.11.0', 'env']) == '22.11.0'
    assert m_urlopen.call_count == 0
    assert not any(
        '--isolate-npm' in call[0][0]
        for call in m_warning.call_args_list)


@pytest.mark.usefixtures('mock_host_platform')
def test_main_isolate_npm_no_warning_with_list():
    with mock.patch.object(
            sys, 'argv',
            ['nodeenv', '--isolate-npm', '--node', '22.11.0', '--list']), \
         mock.patch.object(nodeenv, 'is_WIN', True), \
         mock.patch.object(nodeenv, 'print_node_versions') as m_list, \
         mock.patch.object(nodeenv.logger, 'warning') as m_warning:
        nodeenv.main()
    assert m_list.call_count == 1
    assert not any(
        '--isolate-npm' in call[0][0]
        for call in m_warning.call_args_list)


def test_main_prefer_system_ignored_with_list():
    with mock.patch.object(
            sys, 'argv',
            ['nodeenv', '--prefer-system', '--node', '22.11.0', '--list']), \
         mock.patch('shutil.which', return_value='/usr/bin/node') as m_which, \
         mock.patch.object(nodeenv, 'print_node_versions') as m_list:
        nodeenv.main()
    assert m_list.call_count == 1
    assert m_which.call_count == 0


def test_clear_output():
    assert nodeenv.clear_output(
        bytes('some \ntext', 'utf-8')) == 'some text'


@pytest.mark.parametrize(
    ('path', 'env_bin_dir', 'expected'),
    (
        ('//home://home/env/bin://home/bin', '//home/env/bin',
         '//home://home/bin'),
        ('/usr/bin:/x/env/bin', '/x/env/bin', '/usr/bin'),
        ('/x/env/bin', '/x/env/bin', ''),
    ),
)
def test_remove_env_bin_from_path(path, env_bin_dir, expected):
    assert nodeenv.remove_env_bin_from_path(path, env_bin_dir) == expected


@pytest.mark.skipif(nodeenv.is_WIN, reason='-n system is posix only')
def test_remove_env_bin_from_path_relative_env_dir():
    abs_bin_dir = os.path.join(os.getcwd(), 'env', 'bin')
    assert nodeenv.remove_env_bin_from_path(
        abs_bin_dir + ':/usr/bin', 'env/bin') == '/usr/bin'


@pytest.mark.skipif(nodeenv.is_WIN, reason='symlinks need privileges on win32')
def test_remove_env_bin_from_path_symlinked_env_dir(tmpdir):
    real_bin_dir = tmpdir.mkdir('real').mkdir('bin')
    os.symlink(str(tmpdir.join('real')), str(tmpdir.join('link')))
    assert nodeenv.remove_env_bin_from_path(
        str(tmpdir.join('link', 'bin')) + ':/usr/bin',
        str(real_bin_dir)) == '/usr/bin'


@pytest.mark.parametrize(
    "node_version_file_content, expected_node_version",
    [
        ("v22.14.0", "22.14.0"),
        ("22.14.0", "22.14.0"),
        ("v22.14.0\n", "22.14.0"),
        ("v22.14.0\r\n", "22.14.0"),
    ],
)
def test_node_version_file(node_version_file_content, expected_node_version):
    def custom_exists(path):
        if path == ".node-version":
            return True
        else:
            return os.path.exists(path)

    def custom_open(file_path, *args, **kwargs):
        if file_path == ".node-version":
            return mock.mock_open(read_data=node_version_file_content)()
        else:
            return open(file_path, *args, **kwargs)

    with mock.patch("os.path.exists", new=custom_exists), mock.patch(
        "builtins.open", new=custom_open
    ):
        nodeenv.Config._load([])
        assert nodeenv.Config.node == expected_node_version


class TestGetNodeBinUrl:
    """Tests for get_node_bin_url function"""

    @pytest.mark.parametrize(
        "machine,expected_arch",
        [
            ('x86', 'x86'),
            ('i686', 'x86'),
            ('x86_64', 'x64'),
            ('amd64', 'x64'),
            ('AMD64', 'x64'),
            ('i86pc', 'x64'),
            ('armv6l', 'armv6l'),
            ('armv7l', 'armv7l'),
            ('armv8l', 'armv7l'),
            ('aarch64', 'arm64'),
            ('arm64', 'arm64'),
            ('arm64/v8', 'arm64'),
            ('armv8', 'arm64'),
            ('armv8.4', 'arm64'),
            ('ppc64le', 'ppc64le'),
            ('s390x', 's390x'),
            ('riscv64', 'riscv64'),
        ],
    )
    def test_linux_architectures(self, machine, expected_arch):
        """Test URL generation for various Linux architectures"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(platform, 'system', return_value='Linux'), \
             mock.patch.object(
                 platform, 'machine', return_value=machine), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-linux-{}.tar.gz'.format(expected_arch)
            )
            assert url == expected

    @pytest.mark.parametrize(
        "machine,expected_arch",
        [
            ('x86', 'x86'),
            ('x86_64', 'x64'),
            ('AMD64', 'x64'),
        ],
    )
    def test_windows_architectures(self, machine, expected_arch):
        """Test URL generation for Windows platforms"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(
                platform, 'system', return_value='Windows'), \
             mock.patch.object(
                 platform, 'machine', return_value=machine), \
             mock.patch.object(nodeenv, 'is_WIN', True), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-win-{}.zip'.format(expected_arch)
            )
            assert url == expected

    def test_darwin_x64(self):
        """Test URL generation for macOS x64"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(platform, 'system', return_value='Darwin'), \
             mock.patch.object(
                 platform, 'machine', return_value='x86_64'), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-darwin-x64.tar.gz'
            )
            assert url == expected

    def test_darwin_arm64(self):
        """Test URL generation for macOS ARM64 (Apple Silicon)"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(platform, 'system', return_value='Darwin'), \
             mock.patch.object(platform, 'machine', return_value='arm64'), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-darwin-arm64.tar.gz'
            )
            assert url == expected

    def test_x86_64_musl(self):
        """Test URL generation for x86_64 musl (Alpine Linux)"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(platform, 'system', return_value='Linux'), \
             mock.patch.object(
                 platform, 'machine', return_value='x86_64'), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=True), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-linux-x64-musl.tar.gz'
            )
            assert url == expected

    def test_cygwin(self):
        """Test URL generation for CYGWIN platforms"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(
                platform, 'system', return_value='CYGWIN_NT-10.0'), \
             mock.patch.object(
                 platform, 'machine', return_value='x86_64'), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', True), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-win-x64.zip'
            )
            assert url == expected

    def test_old_node_version(self):
        """Test URL generation for old Node.js version (< 0.5)"""
        root_url = 'https://nodejs.org/download/release/'
        with mock.patch.object(platform, 'system', return_value='Linux'), \
             mock.patch.object(
                 platform, 'machine', return_value='x86_64'), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('0.4.12')
            expected = (
                'https://nodejs.org/download/release/'
                'node-v0.4.12-linux-x64.tar.gz'
            )
            assert url == expected

    def test_freebsd(self):
        """Test URL generation for FreeBSD"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(
                platform, 'system', return_value='FreeBSD'), \
             mock.patch.object(platform, 'machine', return_value='amd64'), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-freebsd-x64.tar.gz'
            )
            assert url == expected

    def test_uppercase_machine_x86_64(self):
        """Test that uppercase X86_64 is handled correctly"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(platform, 'system', return_value='Linux'), \
             mock.patch.object(
                 platform, 'machine', return_value='X86_64'), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-linux-x64.tar.gz'
            )
            assert url == expected

    def test_uppercase_machine_aarch64(self):
        """Test that uppercase AARCH64 is handled correctly"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(platform, 'system', return_value='Linux'), \
             mock.patch.object(
                 platform, 'machine', return_value='AARCH64'), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-linux-arm64.tar.gz'
            )
            assert url == expected

    def test_mixed_case_machine(self):
        """Test that mixed case Aarch64 is handled correctly"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(platform, 'system', return_value='Linux'), \
             mock.patch.object(
                 platform, 'machine', return_value='Aarch64'), \
             mock.patch.object(nodeenv, 'is_WIN', False), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-linux-arm64.tar.gz'
            )
            assert url == expected

    def test_uppercase_machine_amd64(self):
        """Test that uppercase AMD64 (Windows style) is handled correctly"""
        root_url = 'https://nodejs.org/download/release/v18.0.0/'
        with mock.patch.object(
                platform, 'system', return_value='Windows'), \
             mock.patch.object(platform, 'machine', return_value='AMD64'), \
             mock.patch.object(nodeenv, 'is_WIN', True), \
             mock.patch.object(nodeenv, 'is_CYGWIN', False), \
             mock.patch.object(
                 nodeenv, 'is_x86_64_musl', return_value=False), \
             mock.patch.object(
                 nodeenv, 'get_root_url', return_value=root_url):
            url = nodeenv.get_node_bin_url('18.0.0')
            expected = (
                'https://nodejs.org/download/release/v18.0.0/'
                'node-v18.0.0-win-x64.zip'
            )
            assert url == expected


@pytest.mark.parametrize('source_exists', [False, True])
@pytest.mark.parametrize('prebuilt_exists', [False, True])
def test_prebuilt_ignores_source_cache(
        tmp_path, monkeypatch, source_exists, prebuilt_exists):
    args = mock.Mock(node='18.0.0', prebuilt=True, verbose=False)
    env_dir = tmp_path / 'env'
    src_dir = tmp_path / 'src'
    src_dir.mkdir()
    source = src_dir / 'node-v18.0.0'
    if source_exists:
        source.mkdir()
        (source / 'source-only').write_text('source', encoding='utf-8')
    prebuilt = src_dir / 'node-v18.0.0-linux-x64'

    def write_binary(contents):
        (prebuilt / 'bin').mkdir(parents=True, exist_ok=True)
        (prebuilt / 'bin' / 'node').write_text(contents, encoding='utf-8')

    if prebuilt_exists:
        write_binary('cached prebuilt')
    url = 'https://example.com/node-v18.0.0-linux-x64.tar.gz'
    monkeypatch.setattr(nodeenv, 'get_node_bin_url', lambda version: url)
    monkeypatch.setattr(nodeenv, 'is_WIN', False)
    monkeypatch.setattr(nodeenv, 'is_CYGWIN', False)

    def download(url, directory, options):
        write_binary('downloaded prebuilt')

    with mock.patch.object(
            nodeenv, 'download_node_src',
            side_effect=download) as mock_download:
        nodeenv.install_node_wrapped(str(env_dir), str(src_dir), args)

    mock_download.assert_called_once_with(url, str(src_dir), args)
    assert (env_dir / 'bin' / 'node').read_text() == 'downloaded prebuilt'
    assert not (env_dir / 'source-only').exists()
    if source_exists:
        assert (source / 'source-only').read_text() == 'source'


@pytest.mark.parametrize('system, archive_platform, binary', [
    ('posix', 'linux-x64', 'bin/node'),
    ('windows', 'win-x64', 'node.exe'),
    ('cygwin', 'win-x64', 'node.exe'),
])
def test_copy_prebuilt_ignores_source_tree(
        tmp_path, monkeypatch, system, archive_platform, binary):
    env_dir = tmp_path / 'env'
    src_dir = tmp_path / 'src'
    source = src_dir / 'node-v18.0.1'
    source.mkdir(parents=True)
    (source / 'source-only').write_text('source', encoding='utf-8')
    for version, contents in [('18.0.1', 'prebuilt'), ('18.0.10', 'other')]:
        prebuilt = src_dir / ('node-v%s-%s' % (version, archive_platform))
        node = prebuilt / binary
        node.parent.mkdir(parents=True)
        node.write_text(contents, encoding='utf-8')
    monkeypatch.setattr(nodeenv, 'is_WIN', system == 'windows')
    monkeypatch.setattr(nodeenv, 'is_CYGWIN', system == 'cygwin')

    nodeenv.copy_node_from_prebuilt(str(env_dir), str(src_dir), '18.0.1')

    if system == 'posix':
        dest = env_dir
    else:
        dest = env_dir / ('Scripts' if system == 'windows' else 'bin')
    assert (dest / binary).read_text() == 'prebuilt'
    assert not (dest / 'source-only').exists()
    assert (source / 'source-only').read_text() == 'source'


def test_arm64_fallback_copies_x64_prebuilt(tmp_path, monkeypatch):
    args = mock.Mock(node='18.0.0', prebuilt=True, verbose=False)
    env_dir = tmp_path / 'env'
    src_dir = tmp_path / 'src'
    src_dir.mkdir()
    arm_url = 'https://example.com/node-v18.0.0-darwin-arm64.tar.gz'
    x64_url = arm_url.replace('arm64', 'x64')
    monkeypatch.setattr(nodeenv, 'get_node_bin_url', lambda version: arm_url)
    monkeypatch.setattr(nodeenv, 'is_WIN', False)
    monkeypatch.setattr(nodeenv, 'is_CYGWIN', False)

    def download(url, directory, options):
        if url == arm_url:
            raise nodeenv.urllib2.HTTPError(url, 404, 'Not Found', None, None)
        node = src_dir / 'node-v18.0.0-darwin-x64' / 'bin' / 'node'
        node.parent.mkdir(parents=True)
        node.write_text('x64 prebuilt', encoding='utf-8')

    with mock.patch.object(
            nodeenv, 'download_node_src',
            side_effect=download) as mock_download:
        nodeenv.install_node_wrapped(str(env_dir), str(src_dir), args)

    assert mock_download.call_args_list == [
        mock.call(arm_url, str(src_dir), args),
        mock.call(x64_url, str(src_dir), args),
    ]
    assert (env_dir / 'bin' / 'node').read_text() == 'x64 prebuilt'


class TestInstallNode:
    """Tests for install_node and install_node_wrapped functions"""

    def test_install_node_wrapped_success(self, tmpdir):
        """Test successful Node.js installation"""
        args = mock.Mock()
        args.node = '18.0.0'
        args.prebuilt = True
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        bin_url = (
            'https://nodejs.org/download/release/v18.0.0/'
            'node-v18.0.0-linux-x64.tar.gz'
        )
        with mock.patch.object(
                nodeenv, 'get_node_bin_url',
                return_value=bin_url
        ), \
             mock.patch.object(
                 nodeenv, 'download_node_src'
             ) as mock_download, \
             mock.patch.object(
                 nodeenv, 'copy_node_from_prebuilt'
             ) as mock_copy, \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)

            # Verify download was called
            mock_download.assert_called_once_with(
                bin_url,
                src_dir,
                args
            )

            # Verify copy was called
            mock_copy.assert_called_once_with(env_dir, src_dir, '18.0.0')

    def test_install_node_wrapped_from_source(self, tmpdir):
        """Test Node.js installation from source"""
        args = mock.Mock()
        args.node = '18.0.0'
        args.prebuilt = False
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        node_src_dir = os.path.join(src_dir, 'node-v18.0.0')

        src_url = (
            'https://nodejs.org/download/release/v18.0.0/'
            'node-v18.0.0.tar.gz'
        )
        with mock.patch.object(
                nodeenv, 'get_node_src_url',
                return_value=src_url
        ), \
             mock.patch.object(
                 nodeenv, 'download_node_src'
             ) as mock_download, \
             mock.patch.object(
                 nodeenv, 'build_node_from_src'
             ) as mock_build, \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)

            # Verify download was called with source URL
            mock_download.assert_called_once_with(
                src_url,
                src_dir,
                args
            )

            # Verify build was called instead of copy
            mock_build.assert_called_once_with(
                env_dir, src_dir, node_src_dir, args
            )

    def test_install_node_wrapped_arm64_fallback_to_x64(self, tmpdir):
        """Test arm64 fallback to x64 when arm64 is not available"""
        args = mock.Mock()
        args.node = '16.0.0'
        args.prebuilt = True
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        arm64_url = (
            'https://nodejs.org/download/release/v16.0.0/'
            'node-v16.0.0-darwin-arm64.tar.gz'
        )

        # Mock HTTPError for arm64 URL
        def download_side_effect(url, src_dir, args):
            if 'arm64' in url:
                raise nodeenv.urllib2.HTTPError(
                    url, 404, 'Not Found', {}, None
                )
            # x64 download succeeds
            return None

        with mock.patch.object(
                nodeenv, 'get_node_bin_url',
                return_value=arm64_url
        ), \
             mock.patch.object(
                 nodeenv, 'download_node_src',
                 side_effect=download_side_effect
             ) as mock_download, \
             mock.patch.object(
                 nodeenv, 'copy_node_from_prebuilt'
             ) as mock_copy, \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'), \
             mock.patch.object(nodeenv.logger, 'warning'):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)

            # Verify download was called twice: first with arm64, then with x64
            assert mock_download.call_count == 2
            calls = mock_download.call_args_list
            assert 'arm64' in calls[0][0][0]
            assert 'x64' in calls[1][0][0]

            # Verify copy was called after successful x64 download
            mock_copy.assert_called_once()

    def test_install_node_wrapped_http_error_non_arm64(self, tmpdir):
        """Test that a non-arm64 URL is not retried before giving up"""
        args = mock.Mock()
        args.node = '18.0.0'
        args.prebuilt = True
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        x64_url = (
            'https://nodejs.org/download/release/v18.0.0/'
            'node-v18.0.0-linux-x64.tar.gz'
        )

        # Mock HTTPError for x64 URL (no arm64 fallback should happen)
        def download_side_effect(url, src_dir, args):
            raise nodeenv.urllib2.HTTPError(
                url, 404, 'Not Found', {}, None
            )

        with mock.patch.object(
                nodeenv, 'get_node_bin_url',
                return_value=x64_url
        ), \
             mock.patch.object(
                 nodeenv, 'download_node_src',
                 side_effect=download_side_effect
             ) as mock_download, \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'), \
             mock.patch.object(nodeenv.logger, 'error') as mock_error, \
             pytest.raises(SystemExit):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)

        # Verify the failed URL was reported
        assert x64_url in _logged_errors(mock_error)

        # Verify download was called only once (no fallback for x64)
        mock_download.assert_called_once()

    def test_install_node_wrapped_reuses_cached_source(self, tmpdir):
        """Source builds reuse an existing source directory."""
        args = mock.Mock()
        args.node = '18.0.0'
        args.prebuilt = False
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        node_src_dir = os.path.join(src_dir, 'node-v18.0.0')
        os.makedirs(node_src_dir)

        src_url = (
            'https://nodejs.org/download/release/v18.0.0/'
            'node-v18.0.0.tar.gz'
        )
        with mock.patch.object(
                nodeenv, 'get_node_src_url',
                return_value=src_url
        ), \
             mock.patch.object(
                 nodeenv, 'download_node_src'
             ) as mock_download, \
             mock.patch.object(
                 nodeenv, 'build_node_from_src'
             ) as mock_build, \
             mock.patch.object(nodeenv.logger, 'info'):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)

            # Verify download was NOT called
            mock_download.assert_not_called()

            mock_build.assert_called_once_with(
                env_dir, src_dir, node_src_dir, args)

    def test_install_node_restores_newline_on_exception(self, tmpdir):
        """Test that install_node restores newline on exception"""
        args = mock.Mock()
        args.node = '18.0.0'
        args.prebuilt = True

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath

        with mock.patch.object(
                nodeenv, 'install_node_wrapped',
                side_effect=RuntimeError('Test error')
        ), \
             mock.patch.object(nodeenv.logger, 'info') as mock_logger, \
             pytest.raises(RuntimeError):
            nodeenv.install_node(env_dir, src_dir, args)

            # Verify that empty string was logged to restore newline
            calls = [call[0][0] for call in mock_logger.call_args_list]
            assert '' in calls

    def test_install_node_wrapped_prebuilt_vs_source_urls(self, tmpdir):
        """Test that correct URL getter is used for prebuilt vs source"""
        args = mock.Mock()
        args.node = '18.0.0'
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        # Test prebuilt
        args.prebuilt = True
        with mock.patch.object(
                nodeenv, 'get_node_bin_url',
                return_value='bin_url'
        ) as mock_bin_url, \
             mock.patch.object(
                 nodeenv, 'get_node_src_url'
             ) as mock_src_url, \
             mock.patch.object(
                 nodeenv, 'download_node_src'
             ), \
             mock.patch.object(
                 nodeenv, 'copy_node_from_prebuilt'
             ), \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)
            mock_bin_url.assert_called_once()
            mock_src_url.assert_not_called()

        # Test source
        args.prebuilt = False
        with mock.patch.object(
                nodeenv, 'get_node_bin_url'
        ) as mock_bin_url, \
             mock.patch.object(
                 nodeenv, 'get_node_src_url',
                 return_value='src_url'
             ) as mock_src_url, \
             mock.patch.object(
                 nodeenv, 'download_node_src'
             ), \
             mock.patch.object(
                 nodeenv, 'build_node_from_src'
             ), \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)
            mock_src_url.assert_called_once()
            mock_bin_url.assert_not_called()

    def test_install_node_wrapped_arm64_fallback_both_fail(self, tmpdir):
        """Test that both arm64 and x64 failures stop the install"""
        args = mock.Mock()
        args.node = '16.0.0'
        args.prebuilt = True
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        arm64_url = (
            'https://nodejs.org/download/release/v16.0.0/'
            'node-v16.0.0-darwin-arm64.tar.gz'
        )

        # Both arm64 and x64 downloads fail
        def download_side_effect(url, src_dir, args):
            raise nodeenv.urllib2.HTTPError(
                url, 404, 'Not Found', {}, None
            )

        with mock.patch.object(
                nodeenv, 'get_node_bin_url',
                return_value=arm64_url
        ), \
             mock.patch.object(
                 nodeenv, 'download_node_src',
                 side_effect=download_side_effect
             ) as mock_download, \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'), \
             mock.patch.object(nodeenv.logger, 'error'), \
             pytest.raises(SystemExit):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)

        # Both arm64 and x64 should have been tried
        assert mock_download.call_count == 2

    def test_install_node_wrapped_no_copy_after_download_failure(
        self, tmpdir
    ):
        """Test copy_node_from_prebuilt not called after failure"""
        args = mock.Mock()
        args.node = '18.0.0'
        args.prebuilt = True
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        x64_url = (
            'https://nodejs.org/download/release/v18.0.0/'
            'node-v18.0.0-linux-x64.tar.gz'
        )

        # Download fails
        def download_side_effect(url, src_dir, args):
            raise nodeenv.urllib2.HTTPError(
                url, 404, 'Not Found', {}, None
            )

        with mock.patch.object(
                nodeenv, 'get_node_bin_url',
                return_value=x64_url
        ), \
             mock.patch.object(
                 nodeenv, 'download_node_src',
                 side_effect=download_side_effect
             ), \
             mock.patch.object(
                 nodeenv, 'copy_node_from_prebuilt'
             ) as mock_copy, \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'), \
             mock.patch.object(nodeenv.logger, 'error'), \
             pytest.raises(SystemExit):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)

        # Verify copy was NOT called after download failure
        mock_copy.assert_not_called()

    def test_install_node_wrapped_no_build_after_download_failure(
        self, tmpdir
    ):
        """Test build_node_from_src not called after failure"""
        args = mock.Mock()
        args.node = '18.0.0'
        args.prebuilt = False
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        src_url = (
            'https://nodejs.org/download/release/v18.0.0/'
            'node-v18.0.0.tar.gz'
        )

        # Download fails
        def download_side_effect(url, src_dir, args):
            raise nodeenv.urllib2.HTTPError(
                url, 404, 'Not Found', {}, None
            )

        with mock.patch.object(
                nodeenv, 'get_node_src_url',
                return_value=src_url
        ), \
             mock.patch.object(
                 nodeenv, 'download_node_src',
                 side_effect=download_side_effect
             ), \
             mock.patch.object(
                 nodeenv, 'build_node_from_src'
             ) as mock_build, \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'), \
             mock.patch.object(nodeenv.logger, 'error'), \
             pytest.raises(SystemExit):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)

        # Verify build was NOT called after download failure
        mock_build.assert_not_called()

    def test_install_node_wrapped_no_copy_after_arm64_fallback_failure(
        self, tmpdir
    ):
        """Test copy not called when both arm64 and x64 fail"""
        args = mock.Mock()
        args.node = '16.0.0'
        args.prebuilt = True
        args.verbose = False

        env_dir = tmpdir.join('env').strpath
        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)

        arm64_url = (
            'https://nodejs.org/download/release/v16.0.0/'
            'node-v16.0.0-darwin-arm64.tar.gz'
        )

        # Both arm64 and x64 downloads fail
        def download_side_effect(url, src_dir, args):
            raise nodeenv.urllib2.HTTPError(
                url, 404, 'Not Found', {}, None
            )

        with mock.patch.object(
                nodeenv, 'get_node_bin_url',
                return_value=arm64_url
        ), \
             mock.patch.object(
                 nodeenv, 'download_node_src',
                 side_effect=download_side_effect
             ) as mock_download, \
             mock.patch.object(
                 nodeenv, 'copy_node_from_prebuilt'
             ) as mock_copy, \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'), \
             mock.patch.object(nodeenv.logger, 'error'), \
             pytest.raises(SystemExit):
            nodeenv.install_node_wrapped(env_dir, src_dir, args)

        # Verify both attempts were made
        assert mock_download.call_count == 2

        # Verify copy was NOT called after both download failures
        mock_copy.assert_not_called()

    def _run_failing_install(self, tmpdir, url, args, code=404,
                             reason='Not Found'):
        """
        Run install_node_wrapped() with every download answering `code`.

        Returns everything that was passed to logger.error().
        """
        def download_side_effect(url, src_dir, args):
            raise nodeenv.urllib2.HTTPError(url, code, reason, {}, None)

        src_dir = tmpdir.join('src').strpath
        os.makedirs(src_dir)
        url_getter = ('get_node_bin_url' if args.prebuilt
                      else 'get_node_src_url')

        with mock.patch.object(nodeenv, url_getter, return_value=url), \
             mock.patch.object(nodeenv, 'download_node_src',
                               side_effect=download_side_effect), \
             mock.patch('os.path.exists', return_value=False), \
             mock.patch.object(nodeenv.logger, 'info'), \
             mock.patch.object(nodeenv.logger, 'error') as m_error, \
             pytest.raises(SystemExit):
            nodeenv.install_node_wrapped(
                tmpdir.join('env').strpath, src_dir, args)

        return _logged_errors(m_error)

    def test_install_node_wrapped_reports_a_missing_prebuilt_package(
        self, tmpdir
    ):
        """A 404 must be explained, not dumped as a traceback (issue #250)."""
        args = mock.Mock(node='18.0.0', prebuilt=True, verbose=False)
        url = ('https://nodejs.org/download/release/v18.0.0/'
               'node-v18.0.0-linux-x64.tar.gz')

        errors = self._run_failing_install(tmpdir, url, args)

        assert url in errors
        assert 'HTTP 404 Not Found' in errors
        assert '18.0.0' in errors
        assert '--list' in errors
        assert '--source' in errors

    def test_install_node_wrapped_reports_both_urls_when_arm64_also_fails(
        self, tmpdir
    ):
        """The x64 retry must not bury the arm64 404 in a chained traceback."""
        args = mock.Mock(node='16.0.0', prebuilt=True, verbose=False)
        arm64_url = ('https://nodejs.org/download/release/v16.0.0/'
                     'node-v16.0.0-darwin-arm64.tar.gz')

        errors = self._run_failing_install(tmpdir, arm64_url, args)

        assert arm64_url in errors
        assert arm64_url.replace('arm64', 'x64') in errors

    def test_install_node_wrapped_reports_a_missing_source_archive(
        self, tmpdir
    ):
        """--source has no prebuilt package to fall back to."""
        args = mock.Mock(node='18.0.0', prebuilt=False, verbose=False)
        url = ('https://nodejs.org/download/release/v18.0.0/'
               'node-v18.0.0.tar.gz')

        errors = self._run_failing_install(tmpdir, url, args)

        assert url in errors
        assert '--list' in errors
        assert '--source' not in errors

    def test_install_node_wrapped_reports_a_server_error_as_is(self, tmpdir):
        """A 500 is not a missing build, so do not advise another version."""
        args = mock.Mock(node='18.0.0', prebuilt=True, verbose=False)
        url = ('https://nodejs.org/download/release/v18.0.0/'
               'node-v18.0.0-linux-x64.tar.gz')

        errors = self._run_failing_install(
            tmpdir, url, args, code=500, reason='Internal Server Error')

        assert 'HTTP 500 Internal Server Error' in errors
        assert '--list' not in errors


class TestGetEnvDir:
    """Tests for get_env_dir function"""

    def test_with_python_virtualenv_real_prefix(self):
        """Test get_env_dir when using python virtualenv with real_prefix"""
        args = mock.Mock()
        args.python_virtualenv = True
        test_prefix = '/path/to/virtualenv'

        with mock.patch.object(sys, 'real_prefix', test_prefix, create=True), \
             mock.patch.object(sys, 'prefix', test_prefix), \
             mock.patch.dict(os.environ, {}, clear=True):
            result = nodeenv.get_env_dir(args)
            assert result == test_prefix

    def test_with_python_virtualenv_base_prefix(self):
        """Test get_env_dir when using python virtualenv with base_prefix"""
        args = mock.Mock()
        args.python_virtualenv = True
        test_prefix = '/path/to/virtualenv'
        test_base_prefix = '/usr'

        # Remove real_prefix if it exists
        if hasattr(sys, 'real_prefix'):
            with mock.patch.object(sys, 'real_prefix', create=False):
                with mock.patch.object(sys, 'prefix', test_prefix), \
                     mock.patch.object(sys, 'base_prefix', test_base_prefix), \
                     mock.patch.dict(os.environ, {}, clear=True):
                    result = nodeenv.get_env_dir(args)
                    assert result == test_prefix
        else:
            with mock.patch.object(sys, 'prefix', test_prefix), \
                 mock.patch.object(sys, 'base_prefix', test_base_prefix), \
                 mock.patch.dict(os.environ, {}, clear=True):
                result = nodeenv.get_env_dir(args)
                assert result == test_prefix

    def test_with_python_virtualenv_conda_prefix(self, tmpdir):
        """Test get_env_dir when using conda environment"""
        args = mock.Mock()
        args.python_virtualenv = True
        test_prefix = str(tmpdir)
        tmpdir.join('conda-meta', 'history').write('', ensure=True)

        # Remove real_prefix if it exists
        if hasattr(sys, 'real_prefix'):
            with mock.patch.object(sys, 'real_prefix', create=False):
                env_dict = {'CONDA_PREFIX': test_prefix}
                with mock.patch.object(sys, 'prefix', test_prefix), \
                     mock.patch.object(sys, 'base_prefix', test_prefix), \
                     mock.patch.dict(os.environ, env_dict, clear=True):
                    result = nodeenv.get_env_dir(args)
                    assert result == test_prefix
        else:
            env_dict = {'CONDA_PREFIX': test_prefix}
            with mock.patch.object(sys, 'prefix', test_prefix), \
                 mock.patch.object(sys, 'base_prefix', test_prefix), \
                 mock.patch.dict(os.environ, env_dict, clear=True):
                result = nodeenv.get_env_dir(args)
                assert result == test_prefix

    def test_with_python_virtualenv_virtual_env(self):
        """Test get_env_dir when using VIRTUAL_ENV variable"""
        args = mock.Mock()
        args.python_virtualenv = True
        test_prefix = '/path/to/venv'
        virtual_env = '/path/to/virtual/env'

        # Remove real_prefix if it exists
        if hasattr(sys, 'real_prefix'):
            with mock.patch.object(sys, 'real_prefix', create=False):
                env_dict = {'VIRTUAL_ENV': virtual_env}
                with mock.patch.object(sys, 'prefix', test_prefix), \
                     mock.patch.object(sys, 'base_prefix', test_prefix), \
                     mock.patch.dict(os.environ, env_dict, clear=True):
                    result = nodeenv.get_env_dir(args)
                    assert result == virtual_env
        else:
            env_dict = {'VIRTUAL_ENV': virtual_env}
            with mock.patch.object(sys, 'prefix', test_prefix), \
                 mock.patch.object(sys, 'base_prefix', test_prefix), \
                 mock.patch.dict(os.environ, env_dict, clear=True):
                result = nodeenv.get_env_dir(args)
                assert result == virtual_env

    def test_with_python_virtualenv_no_virtualenv_exits(self):
        """Test get_env_dir exits when no virtualenv is available"""
        args = mock.Mock()
        args.python_virtualenv = True
        test_prefix = '/usr'

        # Remove real_prefix if it exists
        if hasattr(sys, 'real_prefix'):
            with mock.patch.object(sys, 'real_prefix', create=False):
                with mock.patch.object(sys, 'prefix', test_prefix), \
                     mock.patch.object(sys, 'base_prefix', test_prefix), \
                     mock.patch.dict(os.environ, {}, clear=True), \
                     pytest.raises(SystemExit) as exc_info:
                    nodeenv.get_env_dir(args)
                assert exc_info.value.code == 2
        else:
            with mock.patch.object(sys, 'prefix', test_prefix), \
                 mock.patch.object(sys, 'base_prefix', test_prefix), \
                 mock.patch.dict(os.environ, {}, clear=True), \
                 pytest.raises(SystemExit) as exc_info:
                nodeenv.get_env_dir(args)
            assert exc_info.value.code == 2

    def test_with_python_virtualenv_dir(self, tmpdir):
        """Test get_env_dir when a virtualenv directory is given"""
        args = mock.Mock()
        args.python_virtualenv = str(tmpdir)

        env_dict = {'VIRTUAL_ENV': '/path/to/other/venv'}
        with mock.patch.dict(os.environ, env_dict, clear=True):
            result = nodeenv.get_env_dir(args)
            assert result == str(tmpdir)

    def test_with_python_virtualenv_missing_dir_exits(self, tmpdir):
        """Test get_env_dir exits when the given virtualenv doesn't exist"""
        args = mock.Mock()
        args.python_virtualenv = str(tmpdir.join('missing'))

        with pytest.raises(SystemExit) as exc_info:
            nodeenv.get_env_dir(args)
        assert exc_info.value.code == 2

    def test_with_python_virtualenv_prefers_virtual_env(self):
        """Test get_env_dir prefers VIRTUAL_ENV over nodeenv's own venv"""
        args = mock.Mock()
        args.python_virtualenv = True
        # nodeenv itself is installed into its own virtualenv
        test_prefix = '/path/to/nodeenv/venv'
        virtual_env = '/path/to/activated/venv'

        env_dict = {'VIRTUAL_ENV': virtual_env}
        with mock.patch.object(sys, 'real_prefix', test_prefix, create=True), \
             mock.patch.object(sys, 'prefix', test_prefix), \
             mock.patch.dict(os.environ, env_dict, clear=True), \
             mock.patch.object(nodeenv.logger, 'warning') as mck:
            result = nodeenv.get_env_dir(args)
            assert result == virtual_env
            # the ignored virtualenv is not silently dropped
            assert mck.call_count == 1
            assert mck.call_args[0][1:] == (virtual_env, test_prefix)

    def test_with_python_virtualenv_same_venv_is_quiet(self):
        """Test get_env_dir doesn't warn when both point to the same venv"""
        args = mock.Mock()
        args.python_virtualenv = True
        test_prefix = '/path/to/venv'

        env_dict = {'VIRTUAL_ENV': test_prefix}
        with mock.patch.object(sys, 'real_prefix', test_prefix, create=True), \
             mock.patch.object(sys, 'prefix', test_prefix), \
             mock.patch.dict(os.environ, env_dict, clear=True), \
             mock.patch.object(nodeenv.logger, 'warning') as mck:
            result = nodeenv.get_env_dir(args)
            assert result == test_prefix
            mck.assert_not_called()

    def test_with_python_virtualenv_system_python_is_quiet(self):
        """Test get_env_dir doesn't warn when nodeenv runs system-wide"""
        args = mock.Mock()
        args.python_virtualenv = True
        virtual_env = '/path/to/activated/venv'

        env_dict = {'VIRTUAL_ENV': virtual_env}
        with mock.patch.object(sys, 'prefix', '/usr'), \
             mock.patch.object(sys, 'base_prefix', '/usr'), \
             mock.patch.dict(os.environ, env_dict, clear=True), \
             mock.patch.object(nodeenv.logger, 'warning') as mck:
            result = nodeenv.get_env_dir(args)
            assert result == virtual_env
            mck.assert_not_called()

    def test_with_python_virtualenv_system_python_uses_conda_prefix(
            self, tmpdir):
        """Test get_env_dir takes CONDA_PREFIX quietly for system python"""
        args = mock.Mock()
        args.python_virtualenv = True
        conda_prefix = str(tmpdir)
        tmpdir.join('conda-meta', 'history').write('', ensure=True)

        env_dict = {'CONDA_PREFIX': conda_prefix}
        with mock.patch.object(sys, 'prefix', '/usr'), \
             mock.patch.object(sys, 'base_prefix', '/usr'), \
             mock.patch.dict(os.environ, env_dict, clear=True), \
             mock.patch.object(nodeenv.logger, 'warning') as mck:
            result = nodeenv.get_env_dir(args)
            assert result == conda_prefix
            mck.assert_not_called()

    def test_with_python_virtualenv_system_python_rejects_conda_base(
            self, tmpdir):
        """Test get_env_dir rejects base CONDA_PREFIX for system python"""
        args = mock.Mock()
        args.python_virtualenv = True
        conda_prefix = str(tmpdir)
        tmpdir.join('conda-meta', 'history').write('', ensure=True)
        tmpdir.mkdir('condabin')

        env_dict = {'CONDA_PREFIX': conda_prefix}
        with mock.patch.object(sys, 'prefix', '/usr'), \
             mock.patch.object(sys, 'base_prefix', '/usr'), \
             mock.patch.dict(os.environ, env_dict, clear=True), \
             mock.patch.object(nodeenv.logger, 'error') as mck, \
             pytest.raises(SystemExit) as exc:
            nodeenv.get_env_dir(args)
        assert exc.value.code == 2
        mck.assert_called_once_with('No python virtualenv is available')

    @pytest.mark.parametrize('exists', (False, True))
    def test_with_python_virtualenv_system_python_rejects_stale_conda_prefix(
            self, tmpdir, exists):
        """Test get_env_dir rejects stale CONDA_PREFIX for system python"""
        args = mock.Mock()
        args.python_virtualenv = True
        conda_prefix = str(tmpdir if exists else tmpdir.join('missing'))

        env_dict = {'CONDA_PREFIX': conda_prefix}
        with mock.patch.object(sys, 'prefix', '/usr'), \
             mock.patch.object(sys, 'base_prefix', '/usr'), \
             mock.patch.dict(os.environ, env_dict, clear=True), \
             mock.patch.object(nodeenv.logger, 'error') as mck, \
             pytest.raises(SystemExit) as exc:
            nodeenv.get_env_dir(args)
        assert exc.value.code == 2
        mck.assert_called_once_with('No python virtualenv is available')

    def test_with_python_virtualenv_venv_keeps_own_prefix(self):
        """Test get_env_dir keeps a venv python with another conda env on"""
        args = mock.Mock()
        args.python_virtualenv = True
        test_prefix = '/path/to/project/.venv'

        env_dict = {'CONDA_PREFIX': '/opt/conda'}
        with mock.patch.object(sys, 'prefix', test_prefix), \
             mock.patch.object(sys, 'base_prefix', '/usr'), \
             mock.patch.dict(os.environ, env_dict, clear=True), \
             mock.patch.object(nodeenv.logger, 'warning') as mck:
            result = nodeenv.get_env_dir(args)
            assert result == test_prefix
            mck.assert_not_called()

    def test_with_python_virtualenv_conda_python_keeps_own_prefix(
            self, tmpdir):
        """Test get_env_dir keeps a conda python with another conda env on"""
        args = mock.Mock()
        args.python_virtualenv = True
        test_prefix = str(tmpdir)
        tmpdir.join('conda-meta', 'history').write('', ensure=True)

        env_dict = {'CONDA_PREFIX': '/opt/conda/envs/web'}
        with mock.patch.object(sys, 'prefix', test_prefix), \
             mock.patch.object(sys, 'base_prefix', test_prefix), \
             mock.patch.dict(os.environ, env_dict, clear=True), \
             mock.patch.object(nodeenv.logger, 'warning') as mck:
            result = nodeenv.get_env_dir(args)
            assert result == test_prefix
            mck.assert_not_called()

    def test_with_python_virtualenv_prefers_virtual_env_over_conda(self):
        """Test get_env_dir prefers VIRTUAL_ENV stacked on CONDA_PREFIX"""
        args = mock.Mock()
        args.python_virtualenv = True
        test_prefix = '/path/to/nodeenv/venv'
        virtual_env = '/path/to/activated/venv'

        env_dict = {'VIRTUAL_ENV': virtual_env,
                    'CONDA_PREFIX': '/path/to/active/conda/env'}
        with mock.patch.object(sys, 'prefix', test_prefix), \
             mock.patch.object(sys, 'base_prefix', '/usr'), \
             mock.patch.dict(os.environ, env_dict, clear=True), \
             mock.patch.object(nodeenv.logger, 'warning') as mck:
            result = nodeenv.get_env_dir(args)
            assert result == virtual_env
            assert mck.call_count == 1
            assert mck.call_args[0][1:] == (virtual_env, test_prefix)

    def test_without_python_virtualenv(self):
        """Test get_env_dir when not using python virtualenv"""
        args = mock.Mock()
        args.python_virtualenv = False
        args.env_dir = '/path/to/node/env'

        result = nodeenv.get_env_dir(args)
        assert result == '/path/to/node/env'

    def test_preserves_unicode_path(self):
        """Environment paths remain text, including non-ASCII characters."""
        args = mock.Mock()
        args.python_virtualenv = False
        args.env_dir = '/path/to/öäü 环境'

        result = nodeenv.get_env_dir(args)
        assert result == args.env_dir
        assert isinstance(result, str)


class TestInstallNpm:
    """Tests for install_npm function"""

    def test_install_npm_basic(self):
        """Test basic npm installation with default settings"""
        args = mock.Mock()
        args.npm = '8.19.2'
        args.no_npm_clean = False
        args.verbose = False

        env_dir = '/path/to/env'
        src_dir = '/path/to/src'

        mock_proc = mock.Mock()
        mock_proc.communicate.return_value = (b'npm installed', None)

        with mock.patch.object(
                subprocess, 'Popen', return_value=mock_proc
        ) as mock_popen, \
             mock.patch.object(nodeenv.logger, 'info') as mock_logger:
            nodeenv.install_npm(env_dir, src_dir, args)

            # Verify subprocess was called correctly
            mock_popen.assert_called_once()
            call_args = mock_popen.call_args

            # Check command
            assert call_args[0][0][0] == 'sh'
            assert call_args[0][0][1] == '-c'
            expected_cmd = '. {0} && npm install -g npm@{1}'.format(
                _quote(os.path.join(env_dir, 'bin', 'activate')),
                '8.19.2'
            )
            assert call_args[0][0][2] == expected_cmd

            # Check environment variables
            env = call_args[1]['env']
            assert env['clean'] == 'yes'
            assert env['npm_install'] == '8.19.2'

            # Check other subprocess parameters
            assert call_args[1]['stdin'] == subprocess.PIPE
            assert call_args[1]['stdout'] == subprocess.PIPE
            assert call_args[1]['stderr'] == subprocess.STDOUT

            # Verify communicate was called
            mock_proc.communicate.assert_called_once()

            # Verify logging
            assert mock_logger.call_count >= 2
            log_calls = [call[0][0] for call in mock_logger.call_args_list]
            assert any('8.19.2' in str(call) for call in log_calls)
            assert any('done' in str(call) for call in log_calls)

    def test_install_npm_with_no_npm_clean(self):
        """Test npm installation with no_npm_clean flag"""
        args = mock.Mock()
        args.npm = 'latest'
        args.no_npm_clean = True
        args.verbose = False

        env_dir = '/test/env'
        src_dir = '/test/src'

        mock_proc = mock.Mock()
        mock_proc.communicate.return_value = (b'', None)

        with mock.patch.object(
                subprocess, 'Popen', return_value=mock_proc
        ) as mock_popen, \
             mock.patch.object(nodeenv.logger, 'info'):
            nodeenv.install_npm(env_dir, src_dir, args)

            # Check that clean='no' when no_npm_clean is True
            call_args = mock_popen.call_args
            env = call_args[1]['env']
            assert env['clean'] == 'no'
            assert env['npm_install'] == 'latest'

    def test_install_npm_verbose_output(self):
        """Test npm installation with verbose output enabled"""
        args = mock.Mock()
        args.npm = '9.0.0'
        args.no_npm_clean = False
        args.verbose = True

        env_dir = '/verbose/env'
        src_dir = '/verbose/src'

        test_output = b'Installing npm 9.0.0...\nDone!'
        mock_proc = mock.Mock()
        mock_proc.communicate.return_value = (test_output, None)

        with mock.patch.object(subprocess, 'Popen', return_value=mock_proc), \
             mock.patch.object(nodeenv.logger, 'info') as mock_logger:
            nodeenv.install_npm(env_dir, src_dir, args)

            # Verify that output was logged when verbose=True
            log_calls = [call[0][0] for call in mock_logger.call_args_list]
            assert test_output in log_calls

    def test_install_npm_latest_version(self):
        """Test npm installation with 'latest' version"""
        args = mock.Mock()
        args.npm = 'latest'
        args.no_npm_clean = False
        args.verbose = False

        env_dir = '/latest/env'
        src_dir = '/latest/src'

        mock_proc = mock.Mock()
        mock_proc.communicate.return_value = (b'', None)

        with mock.patch.object(
                subprocess, 'Popen', return_value=mock_proc
        ) as mock_popen, \
             mock.patch.object(nodeenv.logger, 'info'):
            nodeenv.install_npm(env_dir, src_dir, args)

            # Verify the command uses 'latest'
            call_args = mock_popen.call_args
            command = call_args[0][0][2]
            assert 'npm install -g npm@latest' in command

    def test_install_npm_with_special_chars_in_path(self):
        """Test npm installation with special characters in path"""
        args = mock.Mock()
        args.npm = '8.0.0'
        args.no_npm_clean = False
        args.verbose = False

        env_dir = '/path/with spaces/and (parens)/env'
        src_dir = '/path/src'

        mock_proc = mock.Mock()
        mock_proc.communicate.return_value = (b'', None)

        with mock.patch.object(
                subprocess, 'Popen', return_value=mock_proc
        ) as mock_popen, \
             mock.patch.object(nodeenv.logger, 'info'):
            nodeenv.install_npm(env_dir, src_dir, args)

            # Verify the path is properly quoted
            call_args = mock_popen.call_args
            command = call_args[0][0][2]
            # The path should be quoted to handle special characters
            activate_path = os.path.join(env_dir, 'bin', 'activate')
            quoted_path = _quote(activate_path)
            assert quoted_path in command

    def test_install_npm_environment_inheritance(self):
        """Test that install_npm inherits current environment variables"""
        args = mock.Mock()
        args.npm = '7.0.0'
        args.no_npm_clean = False
        args.verbose = False

        env_dir = '/env'
        src_dir = '/src'

        mock_proc = mock.Mock()
        mock_proc.communicate.return_value = (b'', None)

        test_env = {'TEST_VAR': 'test_value', 'PATH': '/usr/bin'}
        with mock.patch.object(
                subprocess, 'Popen', return_value=mock_proc
        ) as mock_popen, \
             mock.patch.object(nodeenv.logger, 'info'), \
             mock.patch.dict(os.environ, test_env, clear=True):
            nodeenv.install_npm(env_dir, src_dir, args)

            # Check that environment variables are inherited
            call_args = mock_popen.call_args
            env = call_args[1]['env']
            assert env['TEST_VAR'] == 'test_value'
            assert env['PATH'] == '/usr/bin'
            assert env['clean'] == 'yes'
            assert env['npm_install'] == '7.0.0'

    def test_install_npm_specific_version_formats(self):
        """Test npm installation with different version formats"""
        test_versions = ['8.19.2', '10.0.0', '6.14.18', 'latest']

        for version in test_versions:
            args = mock.Mock()
            args.npm = version
            args.no_npm_clean = False
            args.verbose = False

            env_dir = '/env'
            src_dir = '/src'

            mock_proc = mock.Mock()
            mock_proc.communicate.return_value = (b'', None)

            with mock.patch.object(
                    subprocess, 'Popen', return_value=mock_proc
            ) as mock_popen, \
                 mock.patch.object(nodeenv.logger, 'info'):
                nodeenv.install_npm(env_dir, src_dir, args)

                # Verify the version is correctly used in the command
                call_args = mock_popen.call_args
                command = call_args[0][0][2]
                assert f'npm install -g npm@{version}' in command

                # Verify version is in environment
                env = call_args[1]['env']
                assert env['npm_install'] == version


NPM_REGISTRY = 'https://registry.npmjs.org/npm'

# A published npm tarball: everything lives under package/, the scripts in
# bin/ are executable and the workspaces are bundled as plain directories
NPM_TARBALL_FILES = {
    'package/package.json': ('{"name": "npm"}', 0o644),
    'package/bin/npm': ('#!/usr/bin/env bash\n# npm\n', 0o755),
    'package/bin/npm.cmd': (':: npm.cmd\n', 0o755),
    'package/bin/npm-cli.js': ('#!/usr/bin/env node\n// npm-cli\n', 0o755),
    'package/node_modules/@npmcli/config/package.json':
        ('{"name": "@npmcli/config"}', 0o644),
}


def _npm_tarball(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tf:
        for name, (content, mode) in sorted(files.items()):
            data = content.encode('utf-8')
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _npm_registry(spec, version, files):
    """
    Answer like the npm registry does for `spec` (a version or a dist-tag):
    its metadata document, and the tarball that document points to.  Any
    other URL gets a 404.
    """
    tarball = '%s/-/npm-%s.tgz' % (NPM_REGISTRY, version)
    meta = {
        'name': 'npm',
        'version': version,
        'dist': {
            'shasum': '0' * 40,
            'tarball': tarball,
            'fileCount': len(files),
            'integrity': 'sha512-',
        },
    }
    responses = {
        '%s/%s' % (NPM_REGISTRY, spec): json.dumps(meta).encode('utf-8'),
        tarball: _npm_tarball(files),
    }

    def urlopen(url):
        if url not in responses:
            raise nodeenv.urllib2.HTTPError(url, 404, 'Not Found', {}, None)
        return io.BytesIO(responses[url])
    return urlopen


def _npm_env(tmpdir):
    """An environment as install_npm_win finds it: node in, no npm yet"""
    env_dir = tmpdir.mkdir('env')
    env_dir.mkdir('Scripts')
    env_dir.mkdir('bin')
    env_dir.mkdir('src')
    return env_dir


def _install_npm_win(env_dir, spec='8.3.1', version='8.3.1',
                     files=NPM_TARBALL_FILES):
    class args:
        npm = spec

    with mock.patch.object(nodeenv, 'urlopen',
                           _npm_registry(spec, version, files)):
        nodeenv.install_npm_win(env_dir.strpath, env_dir.join('src').strpath,
                                args)


class TestInstallNpmWin:
    """Tests for install_npm_win function"""

    @pytest.mark.parametrize(('spec', 'version'), (
        ('8.3.1', '8.3.1'),
        # the default --npm, a dist-tag the registry resolves
        ('latest', '12.1.0'),
    ))
    def test_install_npm_win_installs_the_registry_tarball(self, tmpdir,
                                                           spec, version):
        """
        The GitHub source archive of npm is not an installable npm: its
        workspace symlinks unpack as text files (npm 8) or the workspaces
        are missing altogether (npm >= 9).
        https://github.com/ekalinin/nodeenv/issues/310
        """
        env_dir = _npm_env(tmpdir)
        with mock.patch.object(nodeenv, 'is_CYGWIN', False):
            _install_npm_win(env_dir, spec, version)

        scripts = env_dir.join('Scripts')
        npm_dir = scripts.join('node_modules', 'npm')
        assert npm_dir.join('node_modules', '@npmcli', 'config',
                            'package.json').read() == \
            '{"name": "@npmcli/config"}'
        assert npm_dir.join('bin', 'npm-cli.js').read() == \
            '#!/usr/bin/env node\n// npm-cli\n'
        assert scripts.join('npm.cmd').read() == ':: npm.cmd\n'
        assert scripts.join('npm-cli.js').read() == \
            '#!/usr/bin/env node\n// npm-cli\n'

    def test_install_npm_win_removes_existing_files(self, tmpdir):
        """A reinstall replaces the npm already in Scripts"""
        env_dir = _npm_env(tmpdir)
        scripts = env_dir.join('Scripts')
        scripts.mkdir('node_modules').mkdir('npm').join('stale.js').write('')
        scripts.join('npm.cmd').write(':: old npm.cmd\n')
        scripts.join('npm-cli.js').write('// old npm-cli\n')

        with mock.patch.object(nodeenv, 'is_CYGWIN', False):
            _install_npm_win(env_dir)

        assert not scripts.join('node_modules', 'npm', 'stale.js').check()
        assert scripts.join('npm.cmd').read() == ':: npm.cmd\n'
        assert scripts.join('npm-cli.js').read() == \
            '#!/usr/bin/env node\n// npm-cli\n'

    def test_install_npm_win_cygwin(self, tmpdir):
        """bin/npm for Cygwin ships in the tarball, no second download"""
        env_dir = _npm_env(tmpdir)
        with mock.patch.object(nodeenv, 'is_CYGWIN', True):
            _install_npm_win(env_dir)

        bin_npm = env_dir.join('bin', 'npm')
        assert bin_npm.read() == '#!/usr/bin/env bash\n# npm\n'
        assert os.access(bin_npm.strpath, os.X_OK)
        assert env_dir.join('bin', 'npm-cli.js').read() == \
            '#!/usr/bin/env node\n// npm-cli\n'
        assert env_dir.join('bin', 'node_modules', 'npm', 'node_modules',
                            '@npmcli', 'config', 'package.json').check(file=1)

    @pytest.mark.skipif(sys.version_info < (3, 12),
                        reason='tarfile has extraction filters since 3.12')
    def test_install_npm_win_keeps_data_filter(self, tmpdir):
        """
        A member pointing out of the unpack directory is refused
        (CVE-2007-4559)
        """
        env_dir = _npm_env(tmpdir)
        files = dict(NPM_TARBALL_FILES)
        files['package/../../escaped'] = ('', 0o644)

        with mock.patch.object(nodeenv, 'is_CYGWIN', False), \
                pytest.raises(tarfile.OutsideDestinationError):
            _install_npm_win(env_dir, files=files)

        assert not env_dir.join('src', 'escaped').check()


class TestCertifi:
    """Tests for the --with-certifi option"""

    def test_urlopen_without_certifi(self):
        """No SSL context is passed when certifi is not in use"""
        with mock.patch.object(nodeenv, 'ignore_ssl_certs', False), \
             mock.patch.object(nodeenv, 'certifi_context', None), \
             mock.patch.object(nodeenv.urllib2, 'urlopen') as m_urlopen:
            nodeenv.urlopen('https://nodejs.org/dist/index.json')

        assert 'context' not in m_urlopen.call_args[1]

    def test_urlopen_with_certifi(self):
        """The context built by main() is reused for every download"""
        with mock.patch.object(nodeenv, 'ignore_ssl_certs', False), \
             mock.patch.object(nodeenv, 'certifi_context',
                               mock.sentinel.certifi_context), \
             mock.patch.object(nodeenv.urllib2, 'urlopen') as m_urlopen:
            nodeenv.urlopen('https://nodejs.org/dist/index.json')

        context = m_urlopen.call_args[1]['context']
        assert context is mock.sentinel.certifi_context

    def test_urlopen_ignore_ssl_certs_wins(self):
        """--ignore_ssl_certs takes precedence over --with-certifi"""
        with mock.patch.object(nodeenv, 'ignore_ssl_certs', True), \
             mock.patch.object(nodeenv, 'certifi_context',
                               mock.sentinel.certifi_context), \
             mock.patch.object(nodeenv.urllib2, 'urlopen') as m_urlopen:
            nodeenv.urlopen('https://nodejs.org/dist/index.json')

        assert m_urlopen.call_args[1]['context'].verify_mode == ssl.CERT_NONE

    def test_make_certifi_context(self):
        certifi = mock.Mock()
        certifi.where.return_value = '/path/to/cacert.pem'

        with mock.patch.dict(sys.modules, {'certifi': certifi}), \
             mock.patch.object(nodeenv.ssl,
                               'create_default_context') as m_context:
            assert nodeenv.make_certifi_context() is m_context.return_value

        m_context.assert_called_once_with(cafile='/path/to/cacert.pem')

    def test_make_certifi_context_without_certifi(self):
        """A missing certifi is reported instead of silently ignored"""
        with mock.patch.dict(sys.modules, {'certifi': None}), \
             mock.patch.object(nodeenv.logger, 'warning') as m_warning:
            assert nodeenv.make_certifi_context() is None

        assert 'certifi is not installed' in m_warning.call_args[0][0]

    def test_with_certifi_is_configurable(self):
        """with_certifi can be set from the config file, like other options"""
        assert 'with_certifi' in nodeenv.Config._default


class TestWritefile:
    """Tests for writefile()"""

    def test_append_starts_on_its_own_line(self, tmpdir):
        """A file not ending with a newline must not swallow the first
        appended line: `:END` plus `@echo off` is a label, not a command
        """
        dest = tmpdir.join('deactivate.bat')
        dest.write('@echo off\n:END')

        nodeenv.writefile(str(dest), '@echo off\nset NODE_VIRTUAL_ENV=\n',
                          append=True)

        assert dest.read() == (
            '@echo off\n:END\n@echo off\nset NODE_VIRTUAL_ENV=\n')

    def test_append_goes_before_a_powershell_signature(self, tmpdir):
        """
        PowerShell refuses to parse code that follows the signature
        block, and the Activate.ps1 python ships on Windows is signed
        """
        dest = tmpdir.join('Activate.ps1')
        dest.write('$env:VIRTUAL_ENV = "C:\\ws"\n'
                   '# SIG # Begin signature block\n'
                   '# MIIF...\n'
                   '# SIG # End signature block\n')

        nodeenv.writefile(
            str(dest), '$env:NODE_VIRTUAL_ENV = "C:\\ws"\n', append=True)

        assert dest.read() == ('$env:VIRTUAL_ENV = "C:\\ws"\n'
                               '$env:NODE_VIRTUAL_ENV = "C:\\ws"\n'
                               '# SIG # Begin signature block\n'
                               '# MIIF...\n'
                               '# SIG # End signature block\n')


def _build_node_from_src(tmpdir, node_version, python2_path):
    args = mock.Mock(node=node_version, load_average=None, jobs='2',
                     without_ssl=False, debug=False, profile=False,
                     make_path='make', verbose=False)
    src_dir = tmpdir.join('src')
    node_src_dir = src_dir.join('node-v%s' % node_version)
    with mock.patch.object(nodeenv.shutil, 'which',
                           return_value=python2_path), \
            mock.patch.object(nodeenv, 'callit') as mck:
        nodeenv.build_node_from_src(
            str(tmpdir.join('env')), str(src_dir), str(node_src_dir), args)
    return src_dir, node_src_dir, mck.call_args_list


def _build_env(call):
    """extra_env passed to callit, positionally or as a keyword"""
    args, kwargs = call
    if 'extra_env' in kwargs:
        return kwargs['extra_env']
    return args[4] if len(args) > 4 else None


def _build_calls(calls):
    return [c for c in calls if c[0][0][0] != 'ln']


@pytest.mark.parametrize('node_version', ['8.8.0', '12.22.12', '22.11.0'])
def test_build_node_from_src_current_node_does_not_link_python(tmpdir,
                                                               node_version):
    """
    since 8.8, node points `python` at the right interpreter itself, so a
    source build does not rewrite PATH, even when python2 is installed
    """
    src_dir, node_src_dir, calls = _build_node_from_src(
        tmpdir, node_version, '/usr/bin/python2')

    assert [c[0][0][0] for c in calls] == [
        './configure', 'make', 'make install']
    for c in calls:
        assert c[0][3] == str(node_src_dir)
        assert not _build_env(c)
    assert not src_dir.join('tmpbin').exists()


@pytest.mark.parametrize('node_version', ['13.0.0', '22.11.0'])
def test_build_node_from_src_node_13_does_not_need_python2(tmpdir,
                                                           node_version):
    """
    since 13, ./configure also runs on Python 3, so a source build works
    without a python2 command
    """
    src_dir, node_src_dir, calls = _build_node_from_src(
        tmpdir, node_version, None)

    assert [c[0][0][0] for c in calls] == [
        './configure', 'make', 'make install']
    for c in calls:
        assert not _build_env(c)
    assert not src_dir.join('tmpbin').exists()


@pytest.mark.parametrize('node_version', ['0.10.25', '8.5.0', '8.7.0'])
def test_build_node_from_src_old_node_points_python_at_python2(tmpdir,
                                                               node_version):
    """
    before 8.8, gyp and make run `python` by name, so `python` in PATH
    is pointed at python2 for the build
    """
    src_dir, node_src_dir, calls = _build_node_from_src(
        tmpdir, node_version, '/usr/bin/python2')

    tmpbin = src_dir.join('tmpbin')
    assert tmpbin.isdir()
    assert calls[0][0][0] == [
        'ln', '-s', '/usr/bin/python2', str(tmpbin.join('python'))]
    build = _build_calls(calls)
    assert [c[0][0][0] for c in build] == [
        './configure', 'make', 'make install']
    for c in build:
        assert c[0][3] == str(node_src_dir)
        assert _build_env(c)['PATH'].startswith(str(tmpbin) + ':')


@pytest.mark.parametrize('node_version', ['0.10.25', '8.7.0', '12.22.12'])
def test_build_node_from_src_old_node_without_python2(tmpdir, node_version):
    """
    building node.js before 13 without python2 fails early with a clear
    error instead of a failed ./configure
    """
    with pytest.raises(OSError, match='python2.*' + node_version):
        _build_node_from_src(tmpdir, node_version, None)
