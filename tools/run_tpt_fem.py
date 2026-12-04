"""Install and run a portable tpt-fem elasticity case locally or on TRUBA."""
import argparse
import hashlib
from pathlib import Path
import shlex
import shutil
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tpt_fem import INSTALL_DIR, check_binary, executable, make_request, solve


def truba_auth():
    from truba_jobs import get_auth

    try:
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtNetwork import QLocalSocket
        from truba_desktop import REPLY_TIMEOUT_MS, _desktop_server_name, _parse_status
        from truba_session_protocol import STATUS_REQUEST
    except ImportError:
        pass
    else:
        app = QCoreApplication.instance() or QCoreApplication([])
        socket = QLocalSocket(app)
        try:
            socket.connectToServer(_desktop_server_name())
            if socket.waitForConnected(REPLY_TIMEOUT_MS):
                if not socket.canReadLine():
                    socket.waitForReadyRead(REPLY_TIMEOUT_MS)
                socket.readLine()
                socket.write(STATUS_REQUEST)
                socket.flush()
                if not socket.canReadLine():
                    socket.waitForReadyRead(REPLY_TIMEOUT_MS)
                if status := _parse_status(bytes(socket.readLine())).session:
                    return status
        finally:
            socket.abort()

    auth = get_auth()
    if auth is None:
        raise RuntimeError('No saved TRUBA login is available in RustMech.')
    return auth


def install_local(binary, *, tests=False):
    if tests:
        from tpt_fem_tests import check_test_binary, test_executable

        check_test_binary(binary)
        target = test_executable()
    else:
        check_binary(binary)
        target = executable()
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_name(f'.{uuid.uuid4().hex}.tmp')
    try:
        shutil.copy2(binary, pending)
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)
    return target


def install_truba(binary, *, tests=False):
    from truba_remote import RemoteContext, RemoteTransport

    with binary.open('rb') as stream:
        header = stream.read(20)
        if header[:6] != b'\x7fELF\x02\x01' or header[18:20] != b'\x3e\x00':
            raise ValueError('TRUBA requires a Linux x86-64 ELF binary.')
        stream.seek(0)
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    transport = RemoteTransport(RemoteContext(transport='ssh'), truba_auth())
    home = transport.command('printf %s "$HOME"').strip()
    runtime = f'{home}/{INSTALL_DIR}'
    name = 'tpt-fem'
    check = 'elasticity --help >/dev/null'
    if tests:
        from tpt_fem_tests import TEST_PROGRAM, TEST_VERSION

        name = TEST_PROGRAM
        runtime = f'{runtime}/{TEST_VERSION}'
        expected = shlex.quote(f'{TEST_PROGRAM} {TEST_VERSION}')
        check = f'--version | grep -Fx -- {expected} >/dev/null'
    target = f'{runtime}/{name}'
    pending = f'{runtime}/.{uuid.uuid4().hex}'
    quoted_pending = shlex.quote(pending)
    transport.command(f'umask 077; mkdir -p -- {shlex.quote(runtime)}')
    try:
        transport.put(binary, pending)
        transport.command(f"set -eo pipefail\nprintf '%s  %s\\n' {digest} {quoted_pending} | sha256sum -c -\n"
                          f'chmod 700 -- {quoted_pending}\n'
                          f'{quoted_pending} {check}\n'
                          f'mv -f -- {quoted_pending} {shlex.quote(target)}')
    finally:
        try:
            transport.command(f'rm -f -- {quoted_pending}')
        except (OSError, RuntimeError) as error:
            print(f'Could not clean the temporary TRUBA upload: {error}', file=sys.stderr)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    install = commands.add_parser('install', help='Install the compiled solver for one target')
    install.add_argument('target', choices=('local', 'truba'))
    install.add_argument('binary', type=Path)
    install.add_argument('--tests', action='store_true', help='Install the material-test executable')
    run = commands.add_parser('run', help='Run an elasticity case with output in a new directory')
    run.add_argument('target', choices=('local', 'truba'))
    run.add_argument('config', type=Path)
    run.add_argument('directory', type=Path)
    run.add_argument('--partition', default='auto')
    run.add_argument('--account', default='')
    run.add_argument('--walltime', default='00:10:00')
    run.add_argument('--memory-mb', type=int, default=4096)
    retrieve = commands.add_parser('retrieve', help='Resume tracking an existing TRUBA case')
    retrieve.add_argument('directory', type=Path)
    args = parser.parse_args()

    try:
        if args.command == 'install':
            installer = install_local if args.target == 'local' else install_truba
            print(installer(args.binary, tests=args.tests))
            return 0
        if args.command == 'retrieve':
            from truba_remote import retrieve_remote_operation

            recovered = retrieve_remote_operation(args.directory / 'remote_job.json', truba_auth())
            result = recovered['result'] if recovered else None
            output = args.directory / 'output'
        else:
            request = make_request(args.config)
            if args.target == 'local':
                output = args.directory
                output.mkdir(parents=True)
                result = solve(request, output)
            else:
                from truba_remote import RemoteContext, run_remote_job

                context = RemoteContext(partition=args.partition, account=args.account, transport='ssh',
                                        walltime=args.walltime, memory_mb=args.memory_mb)
                result, directory = run_remote_job(request, context, truba_auth(), directory=args.directory,
                                                   on_progress=lambda stage: print(stage, flush=True))
                output = directory / 'output'
        if result is None:
            raise RuntimeError('No completed result was returned.')
        print(output / result['tpt_fem_vtk'])
        print(output / result['tpt_fem_log'])
        return 0
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
