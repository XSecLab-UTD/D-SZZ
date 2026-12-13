# D-SZZ

D-SZZ identifies the **bug-/vulnerability-inducing commits** of a fixing commit in
C/C++ projects. It extends the SZZ algorithm with program slicing.

This is the implementation of the paper
[*Exploring Early Vulnerability Analysis via Automatic Identification of
Vulnerability-Introducing Commits*](https://arxiv.org/abs/2611.26739).


## Requirements

- Python 3.8
- git ≥ 2.23
- srcML 1.0

## Installation

With conda:

```bash
conda env create -f environment.yml
conda activate dszz
```

Or with any Python 3.8 environment:

```bash
pip install -r requirements.txt
```

Use the pinned versions in `requirements.txt`. The code relies on the PyDriller 1.x
API, and tree-sitter must stay on 0.21.x to work with tree-sitter-languages 1.10.

## Usage

### A single fixing commit

```bash
python run_dszz.py --commit-url https://github.com/vim/vim/commit/5fa9f23a63651a8abdb074b4fc2ec9b1adc6b089
```

On first use the repository is cloned into `./repos/<name>` (change this with
`--repos-dir`). D-SZZ only reads the clone and never modifies its working tree, so you
can point `--repos-dir` at existing clones. Cloning large projects such as Linux
takes a while.

The command prints the inducing commits found for each fix:

```json
{
  "https://github.com/vim/vim/commit/5fa9f23a...": [
    "071d4279d6ab81b7187b48f3a0fc61e587b6db6c",
    "3e460fd8b72db905fbf9f01b00371384ffc415b8",
    "a68e59590905da9b4448ff1fcac929ad1a18da9e"
  ]
}
```

### A dataset

A dataset is a JSON list of fixing commits with their ground-truth inducing commits:

```json
[
  {"url": "https://github.com/vim/vim/commit/5fa9f23a...", "commit": ["071d4279d6ab..."]}
]
```


```bash
python run_dszz.py --dataset data/vim.json --output results/vim_res.json
python evaluate.py results/vim_res.json
```

The result file maps each fix URL to `[ground truth, detected]`. `evaluate.py` reports:

- **recall**: the fraction of fixes for which at least one ground-truth commit was detected
- **precision**: the fraction of detected commits that are ground-truth commits
- **F1**: the harmonic mean of the two

### Options

| Option | Description |
| --- | --- |
| `--repos-dir DIR` | Where repositories are cloned or looked up (default `./repos`) |
| `--exclude GLOB ...` | Also skip modified files whose name or path matches a glob |
| `--no-default-exclude` | Do not skip `*version.c*` files (see below) |
| `--include-tests` | Also analyse files whose name contains `test`/`Test` (skipped by default) |
| `--details FILE` | Write the per-line blame traces |
| `-v` / `-vv` | INFO / DEBUG logging |



## Repository layout

```
run_dszz.py          command-line entry point
evaluate.py          precision / recall / F1 against a ground truth
dszz/
  szz.py             impacted-line selection, git blame, line tracing
  slicing.py         change-aware program slicing on the fix
  comment_parser.py  comment detection with srcML
tree_climber/        a modified version of tree-climber
data/                evaluation datasets
```

## Citation

```bibtex
@article{qi2026exploring,
  title={Exploring Early Vulnerability Analysis via Automatic Identification of Vulnerability-Introducing Commits},
  author={Qi, Weiliang and Wang, Shu and Li, Youpeng and Guo, Ela and Wang, Xinda},
  journal={arXiv preprint arXiv:2611.26739},
  year={2026}
}
```

## Acknowledgements

- The SZZ skeleton is adapted from the
  [V-SZZ replication package](https://github.com/baolingfeng/V-SZZ/tree/main/ICSE2022ReplicationPackage)
  (Bao et al., *V-SZZ: Automatic Identification of Version Ranges Affected by
  CVE Vulnerabilities*, ICSE 2022) and
  [PySZZ](https://github.com/grosa1/pyszz) (Rosa et al., *Evaluating SZZ
  Implementations Through a Developer-informed Oracle*, ICSE 2021).
- `tree_climber/` is a modified version of TreeClimber by Benjamin Steenhoek, MIT
  licensed. See `tree_climber/LICENSE`.
