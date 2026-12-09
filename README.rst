Node.js virtual environment
===========================

``nodeenv`` (node.js virtual environment) is a tool to create
isolated node.js environments.

It creates an environment that has its own installation directories,
that doesn't share libraries with other node.js virtual environments.

Also the new environment can be integrated with the environment which was built
by virtualenv_ (python).

If you use nodeenv feel free to add your project on wiki: `Who-Uses-Nodeenv`_.

.. _Who-Uses-Nodeenv: https://github.com/ekalinin/nodeenv/wiki/Who-Uses-Nodeenv

.. image:: https://github.com/ekalinin/nodeenv/actions/workflows/main.yml/badge.svg?branch=master
    :target: https://github.com/ekalinin/nodeenv/actions/workflows/main.yml
    :alt: CI

.. contents:: :local:


Install
-------

Global installation
^^^^^^^^^^^^^^^^^^^

Use `pipx`_ to install nodeenv as a command in an isolated Python
environment. Install pipx according to its documentation, then run::

    $ pipx install nodeenv
    $ pipx ensurepath

Open a new terminal after ``pipx ensurepath`` so the directory containing
``nodeenv`` is on ``PATH``. This keeps nodeenv's Python packages separate
from your system Python. Alternatively, use the local installation below.

When using ``nodeenv -p`` with pipx, activate the project's Python virtual
environment first, or pass its path explicitly, for example
``nodeenv -p .venv``. Otherwise Node.js is installed in nodeenv's own pipx
environment and is lost when ``pipx reinstall nodeenv`` recreates it.

From a source checkout, Debian users can instead build and install a
package with `dpkg`_::

    $ ln -s debian-upstream debian
    $ dpkg-buildpackage -uc -us -b
    $ sudo dpkg -i $(ls -1rt ../nodeenv_*.deb | tail -n1)

.. _dpkg: https://www.debian.org/doc/manuals/debian-faq/ch-pkgtools.en.html

Local installation
^^^^^^^^^^^^^^^^^^

On Debian and Ubuntu, install the ``python3-venv`` system package first.
On macOS and Linux, create a Python virtual environment and install
nodeenv with `pip`_::

    $ python3 -m venv .venv
    $ . .venv/bin/activate
    (.venv) $ python -m pip install nodeenv
    (.venv) $ nodeenv --version

If you already use virtualenv_, the environment it creates works as well.
The name ``.venv`` leaves ``env`` available for the Node.js environment
created in the Usage example below.

On Windows with the Python launcher installed, use cmd::

    C:\> py -m venv .venv
    C:\> .venv\Scripts\activate.bat
    (.venv) C:\> python -m pip install nodeenv
    (.venv) C:\> nodeenv --version

PowerShell's execution policy may block ``Activate.ps1``. Activation is
optional; in PowerShell you can invoke the environment's executables
directly::

    PS> py -m venv .venv
    PS> .\.venv\Scripts\python.exe -m pip install nodeenv
    PS> .\.venv\Scripts\nodeenv.exe --version

To run a source checkout, use the activated Python virtual environment
above and clone the GitHub `repository`_::

    (.venv) $ git clone https://github.com/ekalinin/nodeenv.git
    (.venv) $ python ./nodeenv/nodeenv.py --help

To install the latest development version in that activated environment,
use an editable install (requires Git)::

    (.venv) $ python -m pip install -e "git+https://github.com/ekalinin/nodeenv.git#egg=nodeenv"

In an unactivated PowerShell environment, use
``.\.venv\Scripts\python.exe`` in place of ``python``.

.. _repository: https://github.com/ekalinin/nodeenv
.. _pip: https://pypi.org/project/pip/
.. _pipx: https://pipx.pypa.io/

Shell completion
^^^^^^^^^^^^^^^^

``nodeenv --print-completion SHELL`` prints a completion script for bash,
zsh or fish. It needs `shtab`_, which the ``completion`` extra installs::

    $ python -m pip install "nodeenv[completion]"

With pipx, add shtab to nodeenv's environment instead::

    $ pipx inject nodeenv shtab

Then save the script where your shell loads it from.

bash::

    $ mkdir -p ~/.local/share/bash_completion
    $ nodeenv --print-completion bash > ~/.local/share/bash_completion/nodeenv
    $ echo 'source ~/.local/share/bash_completion/nodeenv' >> ~/.bashrc

zsh, as ``_nodeenv`` in a directory on ``fpath``::

    $ mkdir -p ~/.zfunc
    $ nodeenv --print-completion zsh > ~/.zfunc/_nodeenv

and in ``~/.zshrc``, before ``compinit`` runs::

    fpath=(~/.zfunc $fpath)

Instead of the file, ``~/.zshrc`` can run
``eval "$(nodeenv --print-completion zsh)"`` after ``compinit``, at the
cost of starting nodeenv in every new shell. Sourcing the script does not
work in zsh.

fish::

    $ nodeenv --print-completion fish > ~/.config/fish/completions/nodeenv.fish

.. _shtab: https://pypi.org/project/shtab/


Dependency
----------

For nodeenv
^^^^^^^^^^^

* Python 3.10 or later (CI tests CPython 3.10 through 3.14)
* make
* tail

For node.js
^^^^^^^^^^^

* libssl-dev
* Python 2.7 as a ``python2`` command when building Node.js versions older
  than 13 from source; this is separate from the Python 3.10+ interpreter
  that runs nodeenv.

Usage
-----

Basic
^^^^^

Create new environment::

    $ nodeenv env

Activate new environment::

    $ . env/bin/activate

On Windows the environment is created in ``env\Scripts`` instead, with a
script per shell: ``activate.bat`` for cmd, ``Activate.ps1`` for
PowerShell and ``activate`` for posix shells such as git-bash::

    $ . env/Scripts/activate

Check versions of main packages::

    (env) $ node -v
    v0.10.26

    (env) $ npm -v
    1.4.3

Deactivate environment::

    (env) $ deactivate_node

Advanced
^^^^^^^^

Get available node.js versions::

    $ nodeenv --list
    0.0.1   0.0.2   0.0.3   0.0.4   0.0.5   0.0.6   0.1.0
    0.1.2   0.1.3   0.1.4   0.1.5   0.1.6   0.1.7   0.1.8
    0.1.10  0.1.11  0.1.12  0.1.13  0.1.14  0.1.15  0.1.16
    0.1.18  0.1.19  0.1.20  0.1.21  0.1.22  0.1.23  0.1.24
    0.1.26  0.1.27  0.1.28  0.1.29  0.1.30  0.1.31  0.1.32
    0.1.90  0.1.91  0.1.92  0.1.93  0.1.94  0.1.95  0.1.96
    0.1.98  0.1.99  0.1.100 0.1.101 0.1.102 0.1.103 0.1.104
    0.2.1   0.2.2   0.2.3   0.2.4   0.2.5   0.2.6   0.3.0
    0.3.2   0.3.3   0.3.4   0.3.5   0.3.6   0.3.7   0.3.8
    0.4.1   0.4.2   0.4.3   0.4.4   0.4.5   0.4.6

Install node.js "0.4.3" without ssl support with 4 parallel commands
for compilation and npm.js "0.3.17"::

    $ nodeenv --without-ssl --node=0.4.3 --npm=0.3.17 --with-npm --jobs=4 env-4.3

Install node.js from the source::

    $ nodeenv --node=0.10.25 --source env-0.10.25

Install node.js from a mirror::

    $ nodeenv --node=10.19.0 --mirror=https://npm.taobao.org/mirrors/node

A local directory works as a mirror too, if it repeats the layout of
nodejs.org: packages in ``v<version>/`` and, to resolve ``latest``, ``lts``
or a version range, an ``index.json`` next to them::

    $ nodeenv --node=22.14.0 --mirror=file:///srv/node-mirror env-22

A mirror that asks for a login takes it in the URL, with special characters
percent-encoded::

    $ nodeenv --mirror=https://user:p%2Fss@artifactory.example.com/nodejs env

Install the highest node.js release matching a version range::

    $ nodeenv --node=22 env-22
    $ nodeenv --node=4.x env-4
    $ nodeenv --node="^4.3.1" env-4.3
    $ nodeenv --node=">=20 <22" env-20

Ranges use `npm semver syntax`_ and also work in a ``.node-version`` file.

.. _npm semver syntax: https://docs.npmjs.com/cli/v10/using-npm/semver

It's much faster to install from the prebuilt package than Install & compile
node.js from source::

    $ time nodeenv --node=0.10.25 --prebuilt env-0.10.25-prebuilt
     + Install node.js (0.10.25) ... done.

    real    0m6.928s
    user    0m0.408s
    sys     0m1.144s

    $ time nodeenv --node=0.10.25 --source env-0.10.25-src
     + Install node.js (0.10.25) ... done.

    real    4m12.602s
    user    6m34.112s
    sys     0m30.524s

Create a new environment with the system-wide node.js::

    $ nodeenv --node=system

Use the system-wide node.js if it is available, otherwise install the latest
LTS release::

    $ nodeenv --prefer-system --node=lts env

Saving the versions of all installed packages to a file::

    $ . env-4.3/bin/activate
    (env-4.3)$ npm install -g express
    (env-4.3)$ npm install -g jade
    (env-4.3)$ freeze ../prod-requirements.txt

If you want to list locally installed packages use ``-l`` option::

    (env-4.3)$ freeze -l ../prod-requirements.txt

``npm`` and ``corepack`` are installed by node.js itself and are left out of
the list: pinning them would downgrade the copies the next node.js brings.

``freeze`` saves the packages, not the runtime. To pin the node.js version as
well, write it next to the requirements file - nodeenv reads
``.node-version`` from the directory it is run in::

    (env-4.3)$ node --version > ../.node-version

Create an environment from a requirements file::

    $ nodeenv --requirements=../prod-requirements.txt --jobs=4 env-copy

``--requirements`` may be given more than once, and the packages of every file
are installed globally::

    $ nodeenv --requirements=../prod-requirements.txt \
              --requirements=../dev-requirements.txt env-copy

To install packages locally, into ``node_modules`` of the current directory,
use ``--local-requirements``. It accepts the output of ``freeze -l`` and may
also be given more than once::

    $ nodeenv --requirements=../global-requirements.txt \
              --local-requirements=../local-requirements.txt env-copy

Global packages are installed first, then the local ones.

Requirements files are plain text files that contain a list of packages
to be installed. These text files allow you to create repeatable installations.
Requirements file example::

    $ cat ../prod-requirements.txt
    connect@1.3.0
    express@2.2.2
    jade@0.10.4
    mime@1.2.1
    qs@0.0.7

If you already have the python virtualenv tool, and want to use nodeenv and
virtualenv in conjunction, then you should create (or activate) the python
virtual environment::

    # in case of using virtualenv_wrapper
    $ mkvirtualenv my_env

    # in case of using virtualenv
    $ . my_env/bin/activate

and add a node virtual environment to this existing new_venv::

    $ nodeenv -p

If you need to set the path to make used to build node::

	$ nodeenv -m /usr/local/bin/gmake ENV

That's all. Now, all your node.js modules will be installed into your virtual
environment::

    $ workon my_env
    $ npm install -g coffee-script
    $ command -v coffee
    /home/monty/virtualenvs/my_env/bin/coffee

Creating a virtual environment with a custom prompt:

    $ nodeenv --node=12.18.2 --prompt="(myenv)" nodeenv

If environment's directory already exists then you can use ``--force`` option::

    $ nodeenv --requirements=requirements.txt --jobs=4 --force env

If you already have an environment and want to update packages from requirements
file you can use ``--update`` option::

    $ . env-4.3/bin/activate
    (env-4.3)$ nodeenv --requirements=requirements.txt --update env-4.3

If you want to call node from environment without activation then you should
use `shim` script::

    $ ./env-4.3/bin/shim --version
    v0.4.3

Command Line Options
--------------------

Basic options
^^^^^^^^^^^^^

``-n NODE_VER, --node=NODE_VER``
    The node.js version to use, e.g., ``--node=22.11.0``. Also accepts an
    npm-style semver range, which is resolved to the highest matching
    release: ``--node=22``, ``--node=4.x``, ``--node="^4.3.1"``,
    ``--node="~4.3"``, ``--node=">=20 <22"``, ``--node="8 || 10"``.
    The default is the last stable version (``latest``). Use ``lts`` for the
    latest LTS release. Use ``system`` to use system-wide node.

``--prefer-system``
    Use the system-wide node.js if ``nodejs`` or ``node`` is found in
    ``PATH``, otherwise install the version given by ``--node``. A found
    system node is used as is, its version is not checked against
    ``--node``. Set ``prefer_system = True`` in ``~/.nodeenvrc`` to make
    this the default. Ignored on Windows, where system-wide node.js is not
    supported.

``-l, --list``
    Lists available node.js versions.

``-p [VENV_DIR], --python-virtualenv [VENV_DIR]``
    Use the given python virtualenv, or the current one if no directory
    is given: the activated virtualenv from ``VIRTUAL_ENV``, else the
    virtualenv nodeenv runs from. With a conda env active, nodeenv run
    from a conda env uses the conda env it runs from, and nodeenv run from
    a system Python uses an existing named conda env from
    ``CONDA_PREFIX``. It rejects ``base`` and invalid prefixes. Passing a
    directory is required when nodeenv lives in its own virtualenv
    (``pipx``, ``pipsi``, ``uv tool``) and the activated virtualenv
    doesn't export ``VIRTUAL_ENV``. Running it again with the same node
    version does not reinstall node; pass ``--force`` to reinstall.

``-r FILENAME, --requirements=FILENAME``
    Install all the packages listed in the given requirements file globally.
    May be given more than once.

``--local-requirements=FILENAME``
    Install all the packages listed in the given requirements file locally,
    into ``node_modules`` of the current directory. May be given more than
    once.

``--prompt=PROMPT``
    Provides an alternative prompt prefix for this environment.

``--force``
    Force installation in a pre-existing directory, and reinstall node even
    when the requested version is already installed.

``--update``
    Install npm packages from file without reinstalling node.

Installation options
^^^^^^^^^^^^^^^^^^^^

``--prebuilt``
    Install node.js from prebuilt package (default).

``--source``
    Install node.js from the source (Unix only).

``--mirror=URL``
    Set mirror server of nodejs.org to download from. A ``file://`` URL
    points nodeenv at a local directory instead of a server. The
    ``user:password@`` part of the URL goes to the mirror with HTTP Basic
    authentication, and to no other host.

``--cache-dir=DIR``
    Keep the downloaded node.js archives in ``DIR`` and reuse them when
    another environment installs the same version from the same mirror.
    ``~`` is expanded. nodeenv never removes these archives. Not set by
    default, so every environment downloads its own archive. Set
    ``cache_dir = ~/.cache/nodeenv`` in ``~/.nodeenvrc`` to turn it on for
    every run.

``-c, --clean-src``
    Remove "src" directory after installation. This is the default.

``--no-clean-src``
    Keep "src" directory after installation. With ``--source`` it holds the
    downloaded source tree, so a repeated ``--force`` build reuses it.

``--parallel-extract``
    Extract the node.js zip archive on Windows, Cygwin and MSYS 32 files at
    a time, so that a security scanner that checks every new file does not
    hold up the whole install. This is the default.

``--no-parallel-extract``
    Extract the zip archive one file at a time. Set
    ``parallel_extract = False`` in ``~/.nodeenvrc`` to make this the default.

NPM options
^^^^^^^^^^^

``--npm=NPM_VER``
    The npm version to use, e.g., ``--npm=10.0.0``.
    The default is the last available version (``latest``).

``--with-npm``
    Install npm into the new virtual environment. Required for node.js < 0.6.3.
    By default, the npm included with node.js is used.

``--no-npm-clean``
    Skip the npm 0.x cleanup. Cleanup is enabled by default.

``--isolate-npm``
    Keep npm's ``cache`` (``.npm``), ``userconfig`` (``.npmrc``) and
    ``init-module`` (``.npm-init.js``) inside the environment instead of
    ``$HOME``. Useful when ``$HOME`` is missing or read-only, or when the
    environment must not touch the user's npm files. Settings from
    ``~/.npmrc`` such as a private registry or auth tokens are then not seen
    inside the environment. Set ``isolate_npm = True`` in ``~/.nodeenvrc`` to
    make this the default. Ignored on Windows.

Compilation options (Unix only)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

``-j JOBS, --jobs=JOBS``
    Sets number of parallel commands at node.js compilation. The default is 2 jobs.

``--load-average=LOAD``
    Sets maximum load average for executing parallel commands at node.js compilation.

``-m MAKE_PATH, --make=MAKE_PATH``
    Path to make command.

``--without-ssl``
    Build node.js without SSL support.

``--debug``
    Build debug variant of the node.js.

``--profile``
    Enable profiling for node.js.

Other options
^^^^^^^^^^^^^

``-v, --verbose``
    Verbose mode.

``-q, --quiet``
    Quiet mode.

``-C CONFIG_FILE, --config-file=CONFIG_FILE``
    Load a different config file than ``~/.nodeenvrc``.
    Pass an empty string for no config (use built-in defaults).

``--ignore_ssl_certs``
    Ignore SSL certificates for package downloads. **UNSAFE - use at your own risk**.

``--with-certifi``
    Use the `certifi <https://pypi.org/project/certifi/>`_ certificate bundle for
    package downloads instead of the system certificate store. Useful when the
    system store is missing or outdated. If certifi is not installed, a warning is
    printed and the system store is used. Ignored when ``--ignore_ssl_certs`` is
    given. The same result can be achieved without this option by pointing
    ``SSL_CERT_FILE`` at the bundle::

        $ SSL_CERT_FILE=$(python -c 'import certifi; print(certifi.where())') nodeenv env

``--print-completion=SHELL``
    Print the completion script for ``bash``, ``zsh`` or ``fish`` and
    exit. Needs shtab, see `Shell completion`_.

``--version``
    Show program version and exit.

Configuration
-------------
You can use the INI-style file ``~/.nodeenvrc`` to set default values for many options,
the keys in that file are the long command-line option names.
``env_dir`` sets ``DEST_DIR`` for runs that pass neither ``DEST_DIR`` nor ``-p``:
an absolute path, or a path relative to the current directory.

These are the available options and their defaults::

    [nodeenv]
    node = 'latest'
    npm = 'latest'
    with_npm = False
    jobs = '2'
    without_ssl = False
    debug = False
    profile = False
    make = 'make'
    prebuilt = True
    ignore_ssl_certs = False
    with_certifi = False
    mirror = None
    prefer_system = False
    isolate_npm = False
    clean_src = True
    parallel_extract = True

Alternatives
------------

There are several alternatives that create isolated environments:

* `nave <https://github.com/isaacs/nave>`_ - Virtual Environments for Node.
  Nave stores all environments in one directory ``~/.nave``. Can create
  per node version environments using `nave use envname versionname`.
  Can not pass additional arguments into configure (for example --without-ssl)
  Can't run on windows because it relies on a POSIX shell.

* `nvm <https://github.com/creationix/nvm/blob/master/nvm.sh>`_ - Node Version
  Manager. It is necessarily to do `nvm sync` for caching available node.js
  version.
  Can not pass additional arguments into configure (for example --without-ssl)

* virtualenv_ - Virtual Python Environment builder. For python only.

.. _`virtualenv`: https://github.com/pypa/virtualenv

Contributing
------------

See `CONTRIBUTING.md`_ for how to set up nodeenv for development, which
checks a change has to pass, and how to send it.

.. _`CONTRIBUTING.md`:
   https://github.com/ekalinin/nodeenv/blob/master/CONTRIBUTING.md

LICENSE
=======

BSD / `LICENSE <https://github.com/ekalinin/nodeenv/blob/master/LICENSE>`_
