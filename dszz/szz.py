"""
D-SZZ: identify bug-introducing commits for a fixing commit.

1. For every C/C++ file the fix modifies, use program slicing over the change
   (``dszz.slicing``) to select the pre-fix lines related to the fix.
2. ``git blame`` those lines at the parent of the fix.
3. For every blamed line, keep descending: map it onto the parent version of the
   commit that last touched it (by Levenshtein similarity with the lines that
   commit deleted) and blame again, until the line was newly added.
4. The commit at the end of each chain is reported as bug-introducing.

The SZZ skeleton is adapted from the V-SZZ replication package (Bao et al.,
ICSE 2022; https://github.com/baolingfeng/V-SZZ) and 
PySZZ (Rosa et al., ICSE 2021; https://github.com/grosa1/pyszz).
"""
import fnmatch
import logging
import ntpath
import os
import sys
from shutil import rmtree
from tempfile import mkdtemp
from typing import Dict, List, Sequence

import Levenshtein
from git import Repo
from pydriller import GitRepository as PyDrillerGitRepo
from pydriller import ModificationType

from dszz.comment_parser import parse_comments
from dszz.slicing import slice_modified_file

log = logging.getLogger(__name__)

C_CPP_EXTENSIONS = ('c', 'cpp', 'h', 'hpp', 'cc', 'cxx', 'C', 'hh', 'hxx')
LINE_SIMILARITY_THRESHOLD = 0.75

# Files skipped by default. Projects such as vim touch src/version.c in every
# patch just to register the patch number; blaming it only adds noise.
DEFAULT_EXCLUDE = ('*version.c*',)


def _normalise(line_str):
    return ''.join(line_str.strip().split())


def line_similarity(a, b):
    return Levenshtein.ratio(_normalise(a), _normalise(b))


def parse_line_ranges(lines: Sequence[int]) -> List[str]:
    """[3, 4, 5, 9] -> ['3,5', '9,9'] (the format of ``git blame -L``)."""
    ranges = []
    if not lines:
        return ranges
    start = end = int(lines[0])
    for line in lines[1:]:
        line = int(line)
        if line - end == 1:
            end = line
        else:
            ranges.append(f'{start},{end}')
            start = end = line
    ranges.append(f'{start},{end}')
    return ranges


class ImpactedFile:
    """A file modified by the fix, with the pre-fix lines to blame."""

    def __init__(self, file_path: str, modified_lines: List[int]):
        self.file_path = file_path
        self.modified_lines = modified_lines

    def __repr__(self) -> str:
        return f'ImpactedFile(file_path={self.file_path!r}, modified_lines={self.modified_lines})'


class BlameData:
    """One line reported by git blame."""

    def __init__(self, commit, line_num: int, line_str: str, file_path: str):
        self.commit = commit
        self.line_num = line_num
        self.line_str = line_str
        self.file_path = file_path

    def __repr__(self) -> str:
        return (f'BlameData(commit={self.commit.hexsha}, line_num={self.line_num}, '
                f'file_path={self.file_path!r}, line_str={self.line_str!r})')

    def __eq__(self, other) -> bool:
        return isinstance(other, BlameData) and \
            (self.file_path, self.line_num) == (other.file_path, other.line_num)

    def __hash__(self) -> int:
        return hash((self.line_num, self.file_path))


class DSZZ:
    """
    :param repo_name: name of the local clone below ``repos_dir``
    :param repo_url: URL used to clone the repository when it is not present yet
    :param repos_dir: directory holding (or receiving) the clone
    """

    def __init__(self, repo_name: str, repo_url: str, repos_dir: str):
        self.repo_url = repo_url.strip()
        self.repository_path = os.path.join(repos_dir, repo_name)
        if not os.path.isdir(self.repository_path):
            log.info('cloning %s into %s', self.repo_url, self.repository_path)
            Repo.clone_from(url=self.repo_url, to_path=self.repository_path)
        self.repository = Repo(self.repository_path)
        self._pydriller = PyDrillerGitRepo(self.repository_path)
        self._scratch = mkdtemp(prefix='dszz_')
        self._comment_cache: Dict[tuple, list] = {}

    def close(self):
        rmtree(self._scratch, ignore_errors=True)
        self.repository.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ step 1

    def get_impacted_files(self, fix_commit_hash: str,
                           file_ext_to_parse: Sequence[str] = C_CPP_EXTENSIONS,
                           exclude: Sequence[str] = (),
                           skip_tests: bool = True) -> List[ImpactedFile]:
        """
        Select, for each relevant file of the fix, the pre-fix lines to blame:
        the lines found by slicing, or the deleted lines when slicing finds none.

        :param exclude: glob patterns; files whose name or path matches are skipped
        :param skip_tests: skip files whose name contains "test" / "Test"
        """
        fix_commit = self._pydriller.get_commit(fix_commit_hash)
        if len(fix_commit.modifications) == 0 and fix_commit.merge:
            mods = [m for p in (fix_commit.parents[0], fix_commit.parents[-1])
                    for m in self._pydriller.get_commit(p).modifications]
        else:
            mods = fix_commit.modifications

        impacted_files = []
        seen = set()
        for mod in mods:
            if not mod.old_path:  # newly added file
                continue
            ext = mod.filename.split('.')
            if file_ext_to_parse and (len(ext) < 2 or ext[-1] not in file_ext_to_parse):
                continue
            if skip_tests and ('test' in mod.filename or 'Test' in mod.filename):
                continue
            if self._is_excluded(mod, exclude):
                log.debug('excluded: %s', mod.filename)
                continue

            file_path = mod.new_path
            if mod.change_type in (ModificationType.DELETE, ModificationType.RENAME):
                file_path = mod.old_path
            if file_path in seen:
                continue
            seen.add(file_path)

            lines_added = [line for line, _ in mod.diff_parsed['added']]
            lines_deleted = [line for line, _ in mod.diff_parsed['deleted']]

            sliced = slice_modified_file(fix_commit, file_path, lines_added, lines_deleted)
            if sliced:
                impacted_files.append(ImpactedFile(file_path, sliced))
            elif lines_deleted:
                impacted_files.append(ImpactedFile(file_path, lines_deleted))
            else:
                log.info('%s: no line to blame in %s', fix_commit_hash, file_path)

        log.debug('impacted files: %s', impacted_files)
        return impacted_files

    @staticmethod
    def _is_excluded(mod, patterns):
        paths = [p for p in (mod.filename, mod.new_path, mod.old_path) if p]
        return any(fnmatch.fnmatch(p, pat) for pat in patterns for p in paths)

    # --------------------------------------------------------------- steps 2-4

    def find_bic(self, fix_commit_hash: str, impacted_files: List[ImpactedFile]) -> List[dict]:
        """
        Trace every impacted line back to the commit that introduced it.

        :returns: one dict per blamed line; ``previous_commits`` holds the chain
            (commit, line_num, line_str) from the most recent commit to the
            introducing one, i.e. ``previous_commits[-1][0]`` is the BIC.
        """
        results = []
        for imp_file in impacted_files:
            try:
                blame_data = self._blame(f'{fix_commit_hash}^', imp_file.file_path, imp_file.modified_lines)
            except Exception:
                log.warning('blame failed for %s in %s', imp_file.file_path, fix_commit_hash, exc_info=True)
                continue

            for entry in sorted(blame_data, key=lambda b: (b.file_path, b.line_num)):
                try:
                    chain = self._trace_line(entry, imp_file.file_path)
                except Exception:
                    log.warning('tracing failed for %s:%s in %s', imp_file.file_path, entry.line_num,
                                fix_commit_hash, exc_info=True)
                    continue
                results.append({'line_num': entry.line_num, 'line_str': entry.line_str,
                                'file_path': entry.file_path, 'previous_commits': chain,
                                'repo_url': self.repo_url})
        return results

    def _trace_line(self, entry: BlameData, file_path: str):
        chain = []
        blame_result = entry
        while True:
            chain.append((blame_result.commit.hexsha, blame_result.line_num, blame_result.line_str))
            mapped_line_num = self.map_modified_line(blame_result, file_path)
            if mapped_line_num == -1:
                return chain
            blame_result = list(self._blame(f'{blame_result.commit.hexsha}^', file_path, [mapped_line_num]))[0]

    def map_modified_line(self, blame_entry: BlameData, file_path: str) -> int:
        """
        Line number, in the parent of ``blame_entry.commit``, of the line that
        commit replaced with ``blame_entry``; -1 if the line was newly added.
        """
        blame_commit = self._pydriller.get_commit(blame_entry.commit.hexsha)
        for mod in blame_commit.modifications:
            mod_path = mod.new_path
            if mod.change_type in (ModificationType.DELETE, ModificationType.RENAME):
                mod_path = mod.old_path
            if mod_path != file_path:
                continue
            if not mod.old_path:
                return -1
            lines_deleted = mod.diff_parsed['deleted']
            if not lines_deleted:
                return -1
            if blame_entry.line_str:
                best = max(lines_deleted, key=lambda l: (line_similarity(blame_entry.line_str, l[1]),
                                                         sys.maxsize - abs(blame_entry.line_num - l[0])))
                if line_similarity(blame_entry.line_str, best[1]) > LINE_SIMILARITY_THRESHOLD:
                    return best[0]
        return -1

    # ---------------------------------------------------------------- git blame

    def _blame(self, rev: str, file_path: str, modified_lines: Sequence[int], skip_comments: bool = True):
        """``git blame -L ...`` wrapper returning a set of BlameData, comment lines excluded."""
        result = set()
        for entry in self.repository.blame_incremental(rev=rev, L=parse_line_ranges(modified_lines), file=file_path):
            source = self.repository.git.show(f'{entry.commit.hexsha}:{entry.orig_path}')
            source_lines = source.split('\n')
            for line_num in entry.orig_linenos:
                data = BlameData(entry.commit, line_num, source_lines[line_num - 1].strip(), entry.orig_path)
                if skip_comments and self._is_comment(entry.commit.hexsha, entry.orig_path, source, line_num):
                    continue
                result.add(data)
        return result

    def _is_comment(self, sha, path, source, line_num) -> bool:
        key = (sha, path)
        if key not in self._comment_cache:
            self._comment_cache[key] = parse_comments(source, ntpath.basename(path), self._scratch)
        return any(r.start <= line_num <= r.end for r in self._comment_cache[key])
