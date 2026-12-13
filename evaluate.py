#!/usr/bin/env python
"""
Score a D-SZZ result file against its ground truth.

    python evaluate.py results/vim_res.json

The result file maps each fixing-commit URL to [ground-truth BICs, detected BICs]
(the format written by ``run_dszz.py --dataset``). Commits are compared on their
first 8 hex digits, so abbreviated hashes in the ground truth still match.

  recall    = fixes where at least one ground-truth VIC was detected / fixes
  precision = detected commits that are ground-truth VICs / detected commits
"""
import argparse
import json

PREFIX = 8


def evaluate(results):
    fixes = hit_fixes = exact_fixes = empty_fixes = 0
    true_pos = detected_total = gt_total = 0
    for gt, detected in results.values():
        gt = [gt] if isinstance(gt, str) else gt
        if not gt:
            continue
        fixes += 1
        gt_total += len(gt)
        gt = [c[:PREFIX] for c in gt]
        detected = [c[:PREFIX] for c in detected]
        found = sum(1 for c in gt if c in detected)
        true_pos += found
        hit_fixes += found > 0
        exact_fixes += found == len(gt)
        empty_fixes += not detected
        detected_total += len(detected)

    recall = hit_fixes / fixes if fixes else 0.0
    precision = true_pos / detected_total if detected_total else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        'fixes': fixes,
        'ground_truth_bics': gt_total,
        'detected_bics': detected_total,
        'correct_bics': true_pos,
        'fixes_with_a_hit': hit_fixes,
        'fixes_all_found': exact_fixes,
        'fixes_nothing_detected': empty_fixes,
        'recall': recall,
        'precision': precision,
        'f1': f1,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('result_file')
    args = ap.parse_args()
    with open(args.result_file, encoding='utf-8') as f:
        scores = evaluate(json.load(f))
    width = max(map(len, scores))
    for k, v in scores.items():
        print(f'{k:<{width}}  {v:.4f}' if isinstance(v, float) else f'{k:<{width}}  {v}')


if __name__ == '__main__':
    main()
