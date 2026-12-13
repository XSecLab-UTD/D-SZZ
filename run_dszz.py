#!/usr/bin/env python
import argparse
import json
import logging
import os
import sys
import warnings

from tqdm import tqdm

from dszz.szz import C_CPP_EXTENSIONS, DEFAULT_EXCLUDE, DSZZ

log = logging.getLogger('dszz')

# tree_sitter_languages 1.10 + tree-sitter 0.21 emit a harmless deprecation warning on every parser load
warnings.filterwarnings('ignore', category=FutureWarning, module='tree_sitter')


def split_commit_url(url):
    """https://github.com/owner/repo/commit/<sha> -> (repo_url, repo_name, sha)."""
    parts = url.strip().split('/commit/')
    if len(parts) != 2 or not parts[1]:
        raise ValueError(f'not a commit URL: {url}')
    repo_url, sha = parts[0].rstrip('/'), parts[1].strip('/')
    return repo_url, repo_url.split('/')[-1], sha


def run_dszz(repo_url, repo_name, fix_commit, repos_dir, exclude=(), skip_tests=True):
    """
    :returns: (bug-introducing commit hashes, per-line traces)
    """
    with DSZZ(repo_name=repo_name, repo_url=repo_url, repos_dir=repos_dir) as szz:
        impacted = szz.get_impacted_files(fix_commit, file_ext_to_parse=C_CPP_EXTENSIONS,
                                          exclude=exclude, skip_tests=skip_tests)
        traces = szz.find_bic(fix_commit, impacted)
    bics = sorted({t['previous_commits'][-1][0] for t in traces})
    return bics, traces


def load_dataset(path):
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    for d in data:
        if isinstance(d.get('commit'), str):
            d['commit'] = [d['commit']]
        d.setdefault('commit', [])
    return data


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument('--commit-url', nargs='+', metavar='URL', help='fixing commit URL(s)')
    src.add_argument('--dataset', metavar='JSON', help='dataset of fixing commits with ground truth')
    ap.add_argument('-o', '--output', help='result file (default: <dataset>_res.json, or stdout for --commit-url)')
    ap.add_argument('--details', metavar='JSON', help='also write the per-line blame traces here')
    ap.add_argument('--repos-dir', default='repos', help='where repositories are cloned / looked up (default: ./repos)')
    ap.add_argument('--exclude', nargs='*', default=[], metavar='GLOB',
                    help='skip modified files matching these patterns, in addition to the defaults '
                         f'({" ".join(DEFAULT_EXCLUDE)})')
    ap.add_argument('--no-default-exclude', action='store_true',
                    help=f'do not skip the default patterns ({" ".join(DEFAULT_EXCLUDE)})')
    ap.add_argument('--include-tests', action='store_true',
                    help='also analyse files whose name contains "test" (skipped by default)')
    ap.add_argument('-v', '--verbose', action='count', default=0)
    args = ap.parse_args()

    logging.basicConfig(level=[logging.WARNING, logging.INFO, logging.DEBUG][min(args.verbose, 2)],
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    os.makedirs(args.repos_dir, exist_ok=True)
    exclude = list(args.exclude) if args.no_default_exclude else list(DEFAULT_EXCLUDE) + args.exclude

    if args.dataset:
        items = load_dataset(args.dataset)
        output = args.output or os.path.splitext(args.dataset)[0] + '_res.json'
    else:
        items = [{'url': u, 'commit': []} for u in args.commit_url]
        output = args.output

    results, details, failed = {}, {}, []
    for item in tqdm(items, disable=len(items) < 2):
        url = item['url']
        try:
            repo_url, repo_name, sha = split_commit_url(url)
            bics, traces = run_dszz(repo_url, repo_name, sha, args.repos_dir,
                                    exclude=exclude, skip_tests=not args.include_tests)
        except Exception:
            log.error('failed on %s', url, exc_info=True)
            bics, traces = [], []
            failed.append(url)
        results[url] = (item['commit'], bics) if args.dataset else bics
        details[url] = traces

    text = json.dumps(results, indent=2)
    if output:
        os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
        with open(output, 'w', encoding='utf-8') as f:
            f.write(text)
        print(f'results written to {output}', file=sys.stderr)
    else:
        print(text)
    if args.details:
        with open(args.details, 'w', encoding='utf-8') as f:
            json.dump(details, f, indent=2)
    if failed:
        print(f'{len(failed)} fixing commit(s) failed:', *failed, sep='\n  ', file=sys.stderr)
    return 1 if failed and not args.dataset else 0


if __name__ == '__main__':
    sys.exit(main())
