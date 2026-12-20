"""Run the same real rehearsal pipeline for user manifests and bundled demos."""
import argparse
import hashlib
import json
from importlib.resources import files
from pathlib import Path
import platform
import sqlite3

from . import __version__
from .inputs import load_case, no_links
from .model import Diagnostic, InvalidInput, Limits, OutputRequest, SafeError
from .report import validate_destination
from .runner import coordinate_run
from .status import failure_summary


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise InvalidInput('invalid_input')


def _print(summary, label=None):
    prefix = (label + ': ') if label else ''
    print(prefix + f'{summary.status} exit={summary.exit_code} unexpected={summary.unexpected_count} '
          f'expected={summary.expected_count} assertion_failed={summary.assertion_failed_count}')


def _run(manifest, destination):
    limits = Limits()
    manifest = Path(manifest).absolute()
    try:
        case = load_case(manifest, limits)
        summary = coordinate_run(case, limits, sink=OutputRequest(destination, case._input_paths))
    except SafeError as exc:
        # No SQL is dispatched. Protect the manifest location and its parent.
        try:
            no_links(manifest.parent)
        except (OSError, SafeError):
            return failure_summary('invalid_path')
        summary = coordinate_run(None, limits, sink=OutputRequest(destination, (manifest, manifest.parent)),
                                 initial_failure=Diagnostic(exc.code, exc.source))
    return summary


def main(argv=None):
    parser = Parser(prog='migreplay', description='Rehearse SQLite migrations on synthetic data.')
    parser.add_argument('--version', action='version', version=f'MigReplay {__version__} | Python {platform.python_version()} | SQLite {sqlite3.sqlite_version}')
    commands = parser.add_subparsers(dest='command', required=True, parser_class=Parser)
    run = commands.add_parser('run')
    run.add_argument('--manifest', required=True, type=Path)
    run.add_argument('--out-dir', type=Path, default=Path('reports/run'))
    demo_cases = ('notes-loss', 'notes-preserved')
    validate = commands.add_parser('validate', help='Load a case and its SQL sources without running migrations.')
    validate.add_argument('--manifest', required=True, type=Path)
    validate.add_argument('--fingerprint', action='store_true', help='Hash the input bundle without executing SQL.')
    validate.add_argument('--compare', type=Path, metavar='BASE_MANIFEST',
                          help='Compare input files to another case without executing SQL.')
    validate.add_argument('--plan', action='store_true', help='Show migration order and statement counts as JSON.')
    demo = commands.add_parser('demo')
    demo.add_argument('--case', choices=demo_cases, help='Rehearse only the selected bundled migration case.')
    demo.add_argument('--out-dir', type=Path, default=Path('reports/demo'))
    try:
        args = parser.parse_args(argv)
        if args.command == 'validate':
            case = load_case(args.manifest.absolute(), Limits())
            result = {}
            if args.compare is not None:
                baseline = load_case(args.compare.absolute(), Limits())
                previous = {source.label: source.sha256 for source in baseline.sources}
                current = {source.label: source.sha256 for source in case.sources}
                result['changes'] = {
                    'added': sorted(current.keys() - previous.keys()),
                    'removed': sorted(previous.keys() - current.keys()),
                    'modified': sorted(label for label in current.keys() & previous.keys()
                                       if previous[label] != current[label]),
                }
            if args.fingerprint:
                manifest = [[s.label, s.bytes, s.sha256] for s in case.sources]
                payload = json.dumps(manifest, separators=(',', ':'), ensure_ascii=True).encode('ascii')
                result.update(sha256=hashlib.sha256(payload).hexdigest(), sources=len(manifest),
                              bytes=sum(s.bytes for s in case.sources))
            if args.plan:
                result.update({
                    'up': [{'id': m.id, 'statements': len(m.up)} for m in case.migrations],
                    'down': [{'id': m.id, 'statements': len(m.down)} for m in reversed(case.migrations)],
                    'assertions': len(case.assertions),
                    'allowances': len(case.allowances),
                })
            if result:
                print(json.dumps(result))
                return 0
            print(f'valid migrations={len(case.migrations)} assertions={len(case.assertions)}')
            return 0
        if args.command == 'run':
            summary = _run(args.manifest, args.out_dir)
            _print(summary)
            return summary.exit_code
        destination = validate_destination(args.out_dir, ())
        results = []
        for name in ((args.case,) if args.case else demo_cases):
            manifest = Path(str(files('migreplay').joinpath('demo_cases', name, 'case.json')))
            summary = _run(manifest, destination / name)
            _print(summary, name)
            results.append(summary.exit_code)
        return max(results)
    except KeyboardInterrupt:
        summary = failure_summary('cancelled')
    except SafeError as exc:
        summary = failure_summary(exc.code)
    except (OSError, ValueError):
        summary = failure_summary('invalid_input')
    _print(summary)
    return summary.exit_code
