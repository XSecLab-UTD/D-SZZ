"""
Program slicing over the fix commit.

Given a modified C/C++ file, find the identifiers touched by the fix in the
post-fix version and slice backward through each enclosing function's
control-flow graph to the nearest statements that use the same identifiers.
Those statements are mapped onto the pre-fix version and sliced forward from
there. Together with the lines the fix purely deleted, the resulting pre-fix
line numbers are the lines handed to git blame.
"""
import difflib
import logging
import sys
from difflib import SequenceMatcher

from tree_sitter_languages import get_parser

from tree_climber.ast_parser import ASTParser
from tree_climber.cfg_parser import CFGParser

log = logging.getLogger(__name__)

sys.setrecursionlimit(15000)

CPP_MARKERS = ('.cc', '.cpp', '.hh', '.hpp')


# --------------------------------------------------------------------- diffing

def changed_char_ranges(code_before, code_after):
    """Character ranges of ``code_after`` that were inserted or replaced."""
    diff = difflib.SequenceMatcher(None, a=code_before, b=code_after)
    return [(j1, j2) for op, i1, i2, j1, j2 in diff.get_opcodes() if op in ('replace', 'insert')]


def find_pure_deleted_line_numbers(old_code: str, new_code: str):
    """1-based line numbers of ``old_code`` that were deleted without replacement."""
    matcher = difflib.SequenceMatcher(None, old_code.splitlines(), new_code.splitlines())
    deleted = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'delete':
            deleted.extend(range(i1 + 1, i2 + 1))
    return deleted


def get_line_mapping(code1, code2):
    """0-based (old_line, new_line) pairs for the lines unchanged between two versions."""
    matcher = SequenceMatcher(None, code1.splitlines(), code2.splitlines())
    mapping = []
    for a, b, size in matcher.get_matching_blocks():
        mapping.extend((a + i, b + i) for i in range(size))
    return mapping


# ----------------------------------------------------- AST helpers (tree-sitter)

def get_changed_nodes(root_node, start, end):
    """Smallest AST node(s) covering the byte range [start, end)."""
    if (root_node.start_byte == start and root_node.end_byte == end) or \
            (root_node.start_byte + 1 == start and root_node.end_byte + 1 == end):
        return [root_node]
    res = []
    for node in root_node.children:
        if (node.start_byte <= start and node.end_byte >= end) or \
                (node.start_byte + 1 <= start and node.end_byte + 1 >= end):
            return get_changed_nodes(node, start, end)
        elif (node.start_byte >= start and node.end_byte <= end) or \
                (node.start_byte + 1 >= start and node.end_byte + 1 <= end):
            res.append(node)
    return res if res else [root_node]


def find_type_child(node, type):
    result = []
    queue = [node]
    while queue:
        cur_node = queue.pop()
        for n in cur_node.children:
            queue.append(n)
            if n.type == type:
                result.append(n)
    return result


def identifiers(node):
    """(line, name) of every identifier below ``node``."""
    return [(n.start_point[0], n.text.decode()) for n in find_type_child(node, 'identifier')]


def get_identifier(node):
    queue = [node]
    res = []
    while queue:
        n = queue.pop()
        if n.type == 'identifier':
            res.append((n.start_point[0], n.text.decode()))
        else:
            queue.extend(n.children)
    return res


def handle_assignment(node):
    """Variables on the left-hand side of an assignment / declarator."""
    return identifiers(node.children[0])


def handle_if_statement(node):
    result = []
    if find_type_child(node.children[1], 'assignment_expression'):
        for ass in find_type_child(node.children[2], 'assignment_expression'):
            result = handle_assignment(ass)
    else:
        result = identifiers(node.children[1])
    return result


def handle_expression(node):
    result = []
    if node.children[0].type == 'call_expression':
        result = identifiers(node.children[0].children[1])
    if node.children[0].type == 'assignment_expression':
        result = handle_assignment(node.children[0])
    return result


def handle_pattern(node):
    """Map a changed AST node to the (line, variable) pairs it defines or uses."""
    result = []
    if not node:
        return None

    if node.type in ('identifier', 'number_literal') and node.parent:
        parent = node.parent
        if parent.type in ('init_declarator', 'array_declarator'):
            return [(parent.children[0].start_point[0], parent.children[0].text.decode())]
        if parent.type == 'assignment_expression':
            return handle_assignment(parent)
    if node.type == 'identifier':
        result = [(node.start_point[0], node.text.decode())]

    if node.type in ('type_identifier', 'primitive_type') and node.parent:
        parent = node.parent
        if parent.type in ('parameter_declaration', 'declaration'):
            return get_identifier(parent.children[-1])
        if parent.type == 'init_declarator':
            return handle_assignment(parent)

    if node.type == 'if_statement':
        return handle_if_statement(node)

    if node.type == 'expression_statement':
        return handle_expression(node)

    if node.parent:
        node = node.parent
        if node.type == 'expression_statement':
            result = handle_expression(node)
        if node.type == 'return_statement':
            result = identifiers(node.children[1])
        return result
    return None


def collect_function_lines(tree, lines, func_lines, func_start):
    """Group (line, var) pairs by the function definition that contains them."""
    if tree.type == 'function_definition':
        func_start[tree.text] = tree.start_point[0]
        for line, var in lines:
            if tree.start_point[0] <= line <= tree.end_point[0]:
                func_lines.setdefault(tree.text, []).append((line, var))
    for child in tree.children:
        collect_function_lines(child, lines, func_lines, func_start)


# ------------------------------------------------------------ CFG-level slicing

def get_uses(cfg, n):
    """Set of identifiers used in CFG node ``n``."""
    used_ids = set()
    attr = cfg.nodes[n]
    if 'n' in attr:
        q = [attr['n']]
        while q:
            n = q.pop(0)
            if n.type in ('identifier', 'type_identifier', 'primitive_type'):
                used_ids.add(n.text.decode())
            if n.type == 'function_declarator':
                q.extend([n.children[1]])
            elif n.type == 'call_expression':
                if n.children[0].type in ('field_expression', 'call_expression'):
                    q.extend(n.children)
                else:
                    q.extend([n.children[1]])
            else:
                q.extend(n.children)
    return used_ids


def get_line_number_via_node(cfg, node_id, var=None):
    line = None
    for nid, attr in cfg.nodes(data=True):
        if nid == node_id:
            if var:
                for i, text in enumerate(attr['code'].split('\n')):
                    if var in text:
                        line = attr['start'][0] + i
            else:
                line = attr['start'][0]
    return line


def get_node_via_line_number(line_number, cfg):
    return [nid for nid, attr in cfg.nodes(data=True)
            if 'start' in attr and attr['start'][0] <= line_number <= attr['end'][0]]


def predecessors(cfg, node_id):
    return [src for src, dst in cfg.edges() if dst == node_id and src != node_id]


def successors(cfg, node_id):
    return [dst for src, dst in cfg.edges() if src == node_id and dst != node_id]


def slice_backward(code, changed_lines, language='cpp', deleted_lines=()):
    """
    For each function-relative (line, var) in ``changed_lines``, walk the CFG
    backward to the nearest statement that also uses ``var``.
    """
    ast = ASTParser.parse(code, language=language)
    cfg = CFGParser.parse(ast, language=language)
    related_lines = []

    for line, var in changed_lines:
        for node_id in get_node_via_line_number(line, cfg):
            visited = []
            worklist = predecessors(cfg, node_id)
            while worklist:
                related_node = worklist.pop()
                if var in get_uses(cfg, related_node):
                    related_lines.append((get_line_number_via_node(cfg, related_node, var=var), var))
                    break
                for nxt in predecessors(cfg, related_node):
                    if nxt not in visited:
                        visited.append(nxt)
                        worklist.append(nxt)
    return related_lines


def slice_forward(code, changed_lines, language='cpp', deleted_lines=()):
    """
    For each function-relative (line, var) in ``changed_lines``, walk the CFG
    forward to the nearest statement that uses ``var``. When nothing is found
    and the fix deleted no line, fall back to the first return statement met.

    :returns: function-relative 0-based line numbers
    """
    ast = ASTParser.parse(code, language=language)
    cfg = CFGParser.parse(ast, language=language)
    related_lines = []
    return_node = 0  # 0 is FUNC_ENTRY, never a return, so it doubles as "none found"
    for line, var in changed_lines:
        found = False
        for node_id in get_node_via_line_number(line, cfg):
            visited = []
            worklist = successors(cfg, node_id)
            while worklist:
                related_node = worklist.pop()
                attr = cfg.nodes(data=True)[related_node]
                if attr['label'] == 'FUNC_EXIT':
                    continue
                if return_node == 0 and attr['n'].type == 'return_statement':
                    return_node = related_node
                if var in get_uses(cfg, related_node):
                    related_line = get_line_number_via_node(cfg, related_node, var=var)
                    if related_line not in changed_lines:
                        related_lines.append(related_line)
                        found = True
                        break
                for nxt in successors(cfg, related_node):
                    if nxt not in visited:
                        visited.append(nxt)
                        worklist.append(nxt)
            if found:
                break

    if related_lines:
        return related_lines
    if deleted_lines or not return_node:
        return []
    # return_node is a CFG node id; hand back its function-relative line instead
    return [get_line_number_via_node(cfg, return_node)]


# ------------------------------------------------------------------ entry point

def _trim_range(code, start, end):
    """Normalise a changed character range to statement boundaries."""
    if start > end:
        start, end = end, start
    if start == end:
        return None
    while code[start:end][0] in (';', '\n'):
        start += 1
        end += 1
    while code[start:end][-1] == code[start - 1]:
        if code[start - 1] in (';', '\n'):
            break
        start -= 1
        end -= 1
    if code[start:end + 1][-1] == ';':
        end += 1
    if start > end:
        start, end = end, start
    if start == end:
        return None
    while code[start:end][0] == ' ':
        start += 1
    while code[start:end][-1] == '\n':
        end -= 1
    return start, end


def slice_modified_file(fix_commit, file_path, added_lines, deleted_lines):
    """
    Compute the pre-fix lines of ``file_path`` that are related to the change
    made by ``fix_commit``.

    :param fix_commit: PyDriller Commit of the fix
    :param file_path: repository-relative path of the modified file
    :param added_lines: 1-based line numbers added by the fix (post-fix version)
    :param deleted_lines: 1-based line numbers deleted by the fix (pre-fix version)
    :returns: 1-based pre-fix line numbers; empty when slicing finds nothing
    """
    lines = [l - 1 for l in added_lines]

    code = ''
    prev_code = ''
    for mfile in fix_commit.modifications:
        if mfile.new_path == file_path:
            code = mfile.source_code
            prev_code = mfile.source_code_before
    if not code:
        return []

    language = 'cpp' if any(m in file_path for m in CPP_MARKERS) else 'c'
    tree = get_parser('cpp').parse(code.encode('utf-8'))

    # 1. identifiers touched by the change (diff on reversed text, mapped back)
    changed_nodes = []
    for lo, hi in changed_char_ranges(prev_code[::-1], code[::-1]):
        try:
            rng = _trim_range(code, len(code) - hi, len(code) - lo)
        except IndexError:
            continue
        if rng is None:
            continue
        changed_nodes += get_changed_nodes(tree.root_node, *rng)

    line_var = []
    for node in changed_nodes:
        found = handle_pattern(node)
        if found:
            line_var += found
    if not line_var:
        return []

    # 2. backward slice inside each enclosing function of the post-fix file
    func_lines, func_start = {}, {}
    collect_function_lines(tree.root_node, line_var, func_lines, func_start)
    if not func_lines:
        return []

    sliced = []
    for func, flines in func_lines.items():
        offset_lines = [(line - func_start[func], var) for line, var in flines]
        try:
            new_lines = slice_backward(func.decode(), offset_lines, language=language, deleted_lines=deleted_lines)
        except Exception:
            log.debug('slicing failed in %s', file_path, exc_info=True)
            new_lines = []
        sliced += [(l + func_start[func], v) for l, v in new_lines if l]

    # 3. map the sliced lines onto the pre-fix file, then forward slice there
    line_mapping = get_line_mapping(prev_code, code)
    prev_blame_lines = [(old, v) for l, v in sliced for old, new in line_mapping if new == l]

    func_lines, func_start = {}, {}
    prev_tree = get_parser('cpp').parse(prev_code.encode('utf-8'))
    collect_function_lines(prev_tree.root_node, prev_blame_lines, func_lines, func_start)

    forward = []
    for func, flines in func_lines.items():
        offset_lines = [(pl - func_start[func], v)
                        for l in flines
                        for pl, v in prev_blame_lines if l == pl]
        try:
            new_lines = slice_forward(func.decode(), offset_lines, language=language, deleted_lines=deleted_lines)
        except Exception:
            log.debug('forward slicing failed in %s', file_path, exc_info=True)
            new_lines = []
        forward += [l + func_start[func] for l in new_lines if l]

    # 4. add the purely deleted lines
    if forward:
        res_lines = forward + find_pure_deleted_line_numbers(prev_code, code)
    else:
        res_lines = [l for l, v in prev_blame_lines] + find_pure_deleted_line_numbers(prev_code, code)
        if not res_lines and lines:
            # fall back to the statements just around the added block
            code_lines = code.split('\n')
            lo, hi = min(lines) - 1, max(lines) + 1
            if 0 <= lo < len(code_lines) and ';' in code_lines[lo]:
                res_lines.append(lo)
            if 0 <= hi < len(code_lines) and ';' in code_lines[hi]:
                res_lines.append(hi)

    return list(set(l + 1 for l in res_lines))
