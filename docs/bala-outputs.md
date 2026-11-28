# `.bala` extension: declared outputs (`[output]`)

Standard `.bala` files describe inputs (`[file]`, `[directory]`), parameters and how to run a tool,
but not *which files the tool produces*. To chain modules, OnAir Flow adds an optional `[output]`
section. It is ignored by the standard Baryon generators (unknown sections are skipped), so a
`.bala` with `[output]` sections still works everywhere else.

This extension lives in this repository only (parser: `gui/app/bala.py`).

## Syntax

```ini
[output]
name=de_counts                      # port name (letters, digits, _), unique in the file
directory=outdir                    # the [directory] the file is written to (default: outdir)
path=<stem(matrix_path)>_DE.txt     # exactly one of path= / pattern= / regex=
format=tsv                          # optional: file type, used to check connections
multiple=false                      # optional: true = collection of files
optional=false                      # optional: the file may be missing
description=...
```

### `path=` — name known before the run

A template resolved from the module's own values, using the same `<name>` placeholders as `usage=`:

| Placeholder | Value |
|---|---|
| `<param>` | the value of a `[parameter]` |
| `<input>` | the file/folder name (basename) of a `[file]` or `[directory]` |
| `<basename(x)>` | file name of `x` with extensions |
| `<stem(x)>` | file name of `x` without its extension (`reads.fastq.gz` → `reads`) |
| `<ext(x)>` | the extension of `x` (`.fastq.gz`) |

Examples:

```ini
path=DE_FULL.txt                          # constant
path=<stem(matrix_path)>_DE.txt           # experiment_counts.txt -> experiment_counts_DE.txt
path=<sample_id>/outs/atac_fragments.tsv.gz
```

The resulting path must stay inside `directory` (no `..`, not absolute).

### `pattern=` / `regex=` — name decided by the tool at run time

```ini
pattern=*.genes.results                   # glob, relative to directory (** for subfolders)
regex=\.genes\.results$                   # regular expression on the path relative to directory
multiple=true
```

Placeholders work here too and are inserted literally (escaped):
`pattern=<sample_id>*.bam`, `regex=^<stem(matrix_path)>_.*\.pdf$`.

## Semantics

After a step finishes successfully, every declared output is located:

- `multiple=false`: exactly one file must exist/match, otherwise the step fails with an explicit
  message (missing or ambiguous output) and downstream steps are not started;
- `multiple=true`: the output is the list of matching files (at least one unless `optional=true`).

## Connections in a workflow

| From | To | What the input receives |
|---|---|---|
| output folder (`[directory]` flag `out`/`io`) | folder input | the folder |
| output folder | file input | folder + a sub-path written in the connection |
| `[output]` (single file) | file input | the file |
| `[output]` with `multiple=true` | folder input | the folder holding the files |
| `[output]` with `multiple=true` | file input | refused |

When both sides declare `format=`, connections between different formats are refused in the editor.
`format=` is also accepted on `[file]` inputs for this purpose.
