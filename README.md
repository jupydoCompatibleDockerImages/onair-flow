# OnAir Flow

A web GUI and a set of containerised, independent modules to run bioinformatics pipelines described
with the FairFlow [`.bala`](https://github.com/Fairflow-BioinformaticsFramework/baryonlang) format,
either one module at a time or as a **workflow** built by connecting module outputs to module inputs
(Galaxy style).

It ships three module collections:

| Collection | Modules | Images |
|---|---|---|
| **OnAir · multiome CNA** (scATAC + scRNA) | `decrypt` (optional, EGA Crypt4GH) → `arc_count` (cellranger-arc) → `scatomic` (phenotype) → `cna_consensus` (AtaCNV + epiAneufinder + CONGASp, bootstrap robustness, consensus) | built locally on top of existing images |
| **Bulk RNA-seq** ([CAR_NGS_V2](https://github.com/ReproducibleBioinformatics/CAR_NGS_V2)) | `qc_report`, `skewer`, `rsemstarindex`, `rsemstar`, `annotation`, `pca`, `deseq2`, `filter` | public, `ghcr.io/reproduciblebioinformatics/docker4seq-*-v2` |
| **Single cell · rCASC2** (CAR_NGS_V2) | `demultiplexing`, `cellranger_index`, `cellranger_count`, `matrix_reshaper` | built locally (need the 10x cellranger tarball) |

Any other `.bala` file can be uploaded from the GUI.

---

## Install

Requirements: Linux (or WSL2), Docker (your user must be able to run `docker` without sudo), `curl`, `unzip`,
about 25 GB of free disk for images and examples.

```bash
git clone https://github.com/jupydoCompatibleDockerImages/onair-flow.git
cd onair-flow
./install.sh
```

Create the first administrator (you type the password, it is never stored in clear):

```bash
./onair create-admin
```

Then open **http://localhost:3000** and sign in.

The installer:

1. gets the GUI image (`onair/flow-gui`): pulled from GitHub Container Registry when the GitHub
   Action has published it, otherwise built locally from `gui/Dockerfile`;
2. prepares the module images (pulled when published, otherwise built), reusing existing images as they are:
   - `onair/cna` = `jupyter-r-bioinfo:final` from [toolEval](https://github.com/onAir-CNA/toolEval) (downloaded once, ~5 GB) + the pipeline scripts;
   - `onair/scatomic` = `repbioinfo/scatomicr` + wrapper;
   - `onair/decrypt` = `lvarin/crypt4gh` + wrapper;
   - `onair/arc-count` = `repbioinfo/cellranger_atac` (cellranger-arc 2.0.2) + wrapper, only with `--with-arc` (~26 GB);
3. installs the example data in `<data>/examples`;
4. starts the GUI.

Options:

| Option | Meaning |
|---|---|
| `--data DIR` | data folder seen by the GUI (default `~/onair-data`). Everything you analyse must be inside it. |
| `--port N` | GUI port (default 3000) |
| `--with-arc` | also install cellranger-arc (needed to start from FASTQ) |
| `--pull-bulk` | download the bulk RNA-seq images now instead of at their first run |
| `--rcasc2-cellranger FILE` | build the rCASC2 images with this `cellranger-10.1.0.tar` (download it from 10x Genomics) |
| `--build` | build every image locally instead of pulling the published ones |
| `--no-examples`, `--no-start` | skip the example data / do not start the GUI |

`ONAIR_REGISTRY` (default `ghcr.io/jupydocompatibledockerimages`) selects where published images are pulled from;
`ONAIR_MAX_PARALLEL` (default 2) is the number of workflow steps run at the same time.

Control the GUI with `./onair start | stop | restart | status | logs`.

---

## Users and access

Accounts work like JupyterHub with NativeAuthenticator, on top of
[FastAPI-Users](https://github.com/fastapi-users/fastapi-users):

- on the sign-in page anyone can **request access**; the account is created **inactive**;
- an administrator approves, rejects, deactivates or promotes users in the **Users** tab (a badge shows
  the pending requests);
- passwords are stored as argon2 hashes (minimum 10 characters); the session is a signed JWT in an
  `httpOnly`, `SameSite=Lax` cookie (12 h); repeated failed logins are blocked for 15 minutes;
- every user works in `<data>/users/<username>/` (their runs go in `runs/`) and sees only their own
  jobs; `<data>/examples` and `<data>/shared` are readable by everyone, writable by admins only;
  administrators see all data and all jobs;
- module inputs must be readable and outputs writable by the user; only administrators can upload
  new `.bala` files (a `.bala` decides which docker command runs on the host).

Command line: `./onair create-admin`, `./onair users`, `./onair reset-password EMAIL`.

Behind a public address, put the GUI behind an HTTPS reverse proxy and set `ONAIR_COOKIE_SECURE=true`.

---

## Using the GUI

- **Modules** – pick a module, fill in inputs and parameters (folders and files are chosen with the
  built-in browser of your folder), press *Run*. *Export front ends (Baryon)* downloads the scripts
  that Baryon generates for the module: Python, R, Bash (also as functions), Nextflow, Streamflow/CWL,
  Galaxy.
- **Workflow** – drag modules on the canvas and connect an **output** (right side of a node) to an
  **input** (left side). Inputs that are not connected are data you provide: set them in the
  inspector with *Browse*. Modules that declare their output files (`[output]`, see
  [docs/bala-outputs.md](docs/bala-outputs.md)) expose one port per file, e.g.
  `scatomic.normal_cells → cna_consensus.normal_barcodes`; a plain output folder connected to a
  file input needs the file name inside it. Connections between different declared formats are
  refused. Outputs left empty are created under `<data>/users/<you>/runs/<job>/`. Workflows can be
  saved, reloaded (four examples are provided) and exported as Baryon front ends, one folder per node.
- **Batch** (in the workflow toolbar) – run the workflow once per sample. Write `{column}` in any node
  field (e.g. `atac_prefix = LBCL_scAtlas_{sample}_snATAC`, decrypt `files = *{sample}*`), then
  either paste a sample sheet (CSV/TSV with a `sample` column) or let the GUI detect the samples in a
  folder with a regular expression such as `^LBCL_scAtlas_(?P<sample>.+)_snATAC_S1_L001_R1_001`.
  Samples run N at a time; each gets its own folder `runs/<batch>/<sample>/`; failed samples can be
  retried.
- **Data** – browse your folder and the shared ones, create folders, upload files or **whole folders**
  (structure is preserved), download files or folders (as zip), open reports in the browser.
- **Job** – batches and jobs: status of every step (independent steps run in parallel), live log of
  each step, cancel, links to the output folders.
- **Users** (administrators) – approve or reject access requests, manage roles.

### Example workflows

| Example | What it runs | Time on a laptop |
|---|---|---|
| *OnAir · DV90 example* | scATOMIC on 250 DV90 cells, then the three CNA tools with 5 bootstrap replicates and the consensus report | ~30–60 min |
| *Bulk RNA-seq · CAR_NGS_V2 example* | full bulk pipeline on the Drosophila test set (QC → DESeq2 → filter) | ~30 min |
| *Single cell · rCASC2 example* | cellranger index + count on PBMC chr21 (needs the rCASC2 images) | ~20 min |
| *OnAir · full multiome pipeline* | template: decrypt → cellranger-arc → scATOMIC → CNA consensus | hours per sample |

---

## The CNA consensus module

Input: a folder with the 10x ATAC fragment file and the cell barcodes (e.g. the cellranger-arc `outs`)
and, optionally, the barcodes of normal cells (from `scatomic`) used by AtaCNV as diploid reference.

1. **Count matrix** – unique fragments per cell in the 3 102 hg38 1 Mb bins of AtaCNV.
2. **Tools** – AtaCNV (copy ratio, gain > 1.05, loss < 0.95), epiAneufinder (1 Mb windows,
   loss/normal/gain), CONGASp (K = 2–4 chosen by BIC, clone copy numbers projected on the cells).
   Settings follow the [toolEval](https://github.com/onAir-CNA/toolEval) benchmark.
3. **Bootstrap robustness** – every tool is re-run on `n_boot` subsamples keeping each fragment with
   probability `boot_fraction` (binomial thinning of the counts, equivalent to subsampling fragments).
   Each replicate is compared with the full-data result: per-cell/bin agreement and Cohen's kappa,
   agreement of the sample-level calls, correlation of the sample-level profile. Tools are ranked by
   mean kappa.
4. **Consensus** – per cell and bin, weighted vote of the tools (weights = robustness kappa; equal
   weights when `n_boot = 0`). A call needs > 50 % of the weight, otherwise the bin is neutral.
5. **Outputs** (`outdir`):

| File | Content |
|---|---|
| `report.html` | robustness ranking, altered arms, genome-wide profile, heatmaps |
| `robustness_summary.tsv`, `robustness_replicates.tsv` | robustness metrics per tool (mean ± sd) and per replicate |
| `consensus_bins.tsv` | per bin: call and gain/loss cell fraction of every tool, bootstrap stability, consensus |
| `consensus_arms.tsv` | per chromosome arm |
| `consensus_cell_calls.tsv.gz`, `consensus_cell_support.tsv.gz` | per cell × bin consensus (−1/0/1) and its weighted support |
| `tools/<tool>/full/`, `tools/<tool>/boot_XX/` | every result of every tool (`calls.tsv.gz`, `signal.tsv.gz`, …) |

---

## Running modules without the GUI

Every module is a plain `.bala` (in `catalog/`), so it can be turned into a Python/R/Bash script or a
Nextflow/Galaxy/Streamflow tool with [Baryon](https://github.com/Fairflow-BioinformaticsFramework/baryonlang):

```bash
pip install git+https://github.com/Fairflow-BioinformaticsFramework/Baryonlang.git
baryon catalog/onair_multiome/cna_consensus.bala -l nextflow
```

`site/` contains the batch scripts used to process the LBCL atlas (EGAD50000001491) one sample at a
time (`run_all.sh`, 2 samples in parallel, resumable). Copy `site/site.env.example` to `site/site.env`
and set the work area, the data server and the reference; `site.env` is not versioned.

---

## Continuous integration

`.github/workflows/docker.yml` builds the images on every push and publishes them on GitHub Container
Registry (`ghcr.io/<owner>/onair-flow-gui`, `onair-decrypt`, `onair-scatomic`; tags `latest`, version
tags `vX.Y.Z` → `X.Y.Z`, `sha-<commit>`). Pull requests are built but not pushed. `onair-cna` is built
only on a manual run (*Run workflow* → *build_cna*) because its toolEval base image is ~5 GB.
After the first publication make the packages public in the GitHub package settings, so that
`install.sh` can pull them without logging in.

## Repository layout

```
install.sh, onair        installer and start/stop/user-management script
.github/workflows/       image builds (GitHub Actions)
gui/                     FastAPI backend + web front end (port 3000)
catalog/<collection>/    .bala files shown in the GUI
modules/<module>/        Dockerfile + scripts of the OnAir modules
workflows/               example workflows
site/                    LBCL batch processing on the OnAir servers
```

## Notes

- The GUI runs module containers through the host Docker socket; the data folder is mounted at the
  same path inside the GUI, so no data is copied and no docker-in-docker is needed. Anyone who can
  open the GUI can start containers on the host: expose port 3000 only on trusted networks.
- Module containers run as root (as their images do), so files they write in the data folder belong
  to root.
