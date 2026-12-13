"""
Locate comment line ranges in C/C++ source with srcML (https://www.srcml.org/).

Adapted from the V-SZZ replication package (Bao et al., "V-SZZ: Automatic
Identification of Version Ranges Affected by CVE Vulnerabilities", ICSE 2022),
and PySZZ (Rosa et al., "Evaluating SZZ Implementations
Through a Developer-informed Oracle", ICSE 2021).
"""
import logging
import os
import re
import subprocess
from collections import namedtuple

log = logging.getLogger(__name__)

CommentRange = namedtuple('CommentRange', 'start end')
SRCML_FILE_EXT = ('.c', '.h', '.hh', '.hpp', '.hxx', '.cxx', '.cpp', '.cc', '.cs', '.java')

_START = re.compile(r'pos:start="(\d+):')
_END = re.compile(r'pos:end="(\d+):')


def parse_comments(file_str: str, file_name: str, temp_dir: str):
    """Return the CommentRange list of ``file_str`` (named ``file_name``)."""
    ranges = []
    if not file_name.endswith(SRCML_FILE_EXT):
        log.debug('file not supported by srcML: %s', file_name)
        return ranges

    os.makedirs(temp_dir, exist_ok=True)
    tmp_file = os.path.join(temp_dir, 'temp_' + file_name)
    with open(tmp_file, 'w', encoding='utf-8', errors='ignore') as f:
        f.write(file_str)
    try:
        proc = subprocess.run(['srcml', '--position', tmp_file],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.stdout.decode('utf-8', errors='ignore').splitlines()
        if proc.returncode == 0:
            for line in out:
                line = line.strip()
                if line.startswith('<comment'):
                    ranges.append(CommentRange(start=int(_START.search(line).group(1)),
                                               end=int(_END.search(line).group(1))))
        else:
            log.error('srcml failed on %s: %s', file_name, '\n'.join(out))
    finally:
        if os.path.isfile(tmp_file):
            os.remove(tmp_file)
    return ranges
