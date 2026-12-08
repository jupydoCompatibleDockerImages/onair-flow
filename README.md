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

## Running it as a service

### Accounts

- Anyone can **request access** from the sign-in page; they must accept the **terms of use** (PDF).
  The account stays pending until an administrator approves it in the **Users** tab.
- Passwords: argon2 hashes, at least 10 characters. Session: signed cookie (`httpOnly`, 12 h).
  Repeated failed logins are blocked for 15 minutes.
- Each user works in `<data>/users/<username>/` and sees only their own data and jobs;
  `<data>/examples` and `<data>/shared` are read-only for everyone. Only administrators can upload
  new `.bala` files.
- Administrators can approve, deactivate, promote or **delete an account, optionally with all its data**.
- Command line: `./onair create-admin`, `./onair users`, `./onair reset-password EMAIL`.

### Plans, queue and quotas

| | free | premium |
|---|---|---|
| analyses at the same time | 1 (default) | N (default 3) |
| priority in the queue | 0 | higher (default 10): goes first |
| storage quota | 50 GB (default) | 500 GB (default) |

Every analysis enters a **queue**: the next one to start is the highest-priority, oldest job whose
owner is below their limit, as long as the server limit (*analyses running at the same time*) is not
reached. Users see their position in the queue. Batches follow the same rules (a free user's samples
run one at a time). All values are set in **Users → Service settings** (defaults applied when a user
changes plan) and can be adjusted per user in the table. Payments are not handled: an administrator
moves a user to premium.

Resource caps for every analysis container: `ONAIR_MAX_MEMORY` (e.g. `16g`), `ONAIR_MAX_CPUS`
(e.g. `6`), `ONAIR_MAX_CONTAINERS` (containers running at once), set in `onair.env`.

### Terms of use

The terms are a PDF shown at sign-up. A placeholder is included; upload the real one in
**Users → Terms of use**: every user is asked to accept the new version at the next visit, and
cannot start analyses until they do.

### Getting data in

- **Upload from the browser**, files or whole folders. Large files are sent in 64 MB pieces: if
  the connection drops, uploading the same file again resumes where it stopped.
- **Import from URL** (http, https, ftp): the server downloads the file into the current folder.
  Addresses of private or local networks are refused.
- Uploaded data appear immediately in the **Data** tab and in every *Browse* dialog of the modules
  and workflows, and count toward the user's quota; users can delete their own files.

### Public access (HTTPS)

Passwords and the session cookie must travel over HTTPS. Two ways, set in `onair.env` next to `./onair`:

- **Behind a reverse proxy** (recommended: the proxy holds the certificate). The GUI listens only on this machine,
  the proxy forwards to it:
  ```bash
  ONAIR_BIND=127.0.0.1
  ONAIR_COOKIE_SECURE=true
  ONAIR_TRUSTED_PROXIES=172.17.0.1   # docker bridge gateway: the proxy's address as the GUI container sees it
  ```
  nginx example (any port the firewall allows, e.g. 8443, with the host's existing certificate):
  ```nginx
  server {
      listen 8443 ssl;
      server_name your.host.name;
      ssl_certificate     /etc/letsencrypt/live/your.host.name/fullchain.pem;
      ssl_certificate_key /etc/letsencrypt/live/your.host.name/privkey.pem;
      client_max_body_size 0;            # large uploads go in 64 MB chunks
      location / {
          proxy_pass http://127.0.0.1:3000;
          proxy_set_header Host $host;
          proxy_set_header X-Forwarded-For $remote_addr;
          proxy_set_header X-Forwarded-Proto https;
          proxy_read_timeout 600s;
      }
  }
  ```
- **HTTPS served by the GUI itself** (no proxy): `ONAIR_TLS_CERT=/path/cert.pem` and `ONAIR_TLS_KEY=/path/key.pem`,
  or `ONAIR_TLS=self-signed` to create a certificate in `tls/` (browsers warn the first time; the connection is
  encrypted all the same). The secure cookie is then switched on automatically.

### Resources

`onair.env`: `ONAIR_MAX_MEMORY` and `ONAIR_MAX_CPUS` cap every analysis container (e.g. `32g`, `8`), `ONAIR_MAX_PARALLEL`
and `ONAIR_MAX_CONTAINERS` limit how many run together. Modules that need more memory get their own limit, e.g.
`ONAIR_MODULE_MEMORY=carngs_sci/sci_step1=64g` (SCI aligns to a human+mouse STAR index, about 60 GB of RAM).

### Two-factor authentication

Every account signs in with its password **and** a 6-digit code from an authenticator app (TOTP, RFC 6238:
Google or Microsoft Authenticator, FreeOTP, …). At the first sign-in the user scans a QR code and receives ten
single-use recovery codes. Lost phone: an administrator clicks *Reset 2FA* in the Users tab (or
`./onair reset-2fa EMAIL`) and the user sets it up again at the next sign-in. `ONAIR_REQUIRE_2FA=false` turns the
requirement off.

The rate limits on sign-in and sign-up count per client address: with a proxy, set `ONAIR_TRUSTED_PROXIES`, or
all users would share one counter. Every page is sent with a Content-Security-Policy and the usual security headers.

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

### Pipelines in the catalog

- **OnAir · multiome CNA** (this repository).
- **Bulk RNA-seq · docker4seq v2** and **Single cell · rCASC2** (from [CAR_NGS_V2](https://github.com/ReproducibleBioinformatics/CAR_NGS_V2), with `[output]` sections for the workflow editor).
- **CAR-NGS** pipelines (16S, ATAC-seq, bulk RNA-seq, Detect-seq, HTGTS, SCI, single-cell RNA-seq, WGS): installed by
  `install.sh` straight from [CAR-NGS_Backend](https://github.com/Fairflow-BioinformaticsFramework/CAR-NGS_Backend),
  so they follow the official version (`--no-carngs` to skip). They live in `<data>/.onair/catalog`.

### Example workflows

Example data are attached to the `examples-v1` release and downloaded by `install.sh` into `<data>/examples`:
`onair_cell_lines` (two cancer cell lines, 250 cells each, anonymised) and `onair_fastq_mini` (public 10x
multiome PBMC reads, CC BY 4.0, reduced to 2 × 100 cells; one-sample and batch folders). With `--with-arc` the
installer also downloads the 10x GRCh38 cellranger-arc reference (about 15 GB).

| Example | What it runs | Time on a laptop |
|---|---|---|
| *OnAir · cell line example* | one anonymised cancer cell line (250 cells): the three CNA tools with 5 bootstrap replicates and the consensus report, then CNA from the RNA of the same cells compared with the ATAC calls | ~30–60 min |
| *OnAir · cell line batch example* | the same for every sample folder (Batch tab, two cell lines) | ~1–2 h |
| *OnAir · FASTQ example* | mini multiome sample (public 10x PBMC, 100 cells): cellranger-arc, CNA from ATAC and from RNA (needs `--with-arc`) | ~30–45 min |
| *OnAir · FASTQ batch example* | the same for a folder with two FASTQ samples (Batch tab) | ~1–1.5 h |
| *Bulk RNA-seq · CAR_NGS_V2 example* | full bulk pipeline on the Drosophila test set (QC → DESeq2 → filter) | ~30 min |
| *Single cell · rCASC2 example* | cellranger index + count on PBMC chr21 (needs the rCASC2 images) | ~20 min |
| *OnAir · full multiome pipeline* | template: decrypt → cellranger-arc → scATOMIC → CNA consensus | hours per sample |

---

## The CNA consensus module

Input: a folder with the 10x ATAC fragment file and the cell barcodes (e.g. the cellranger-arc
`outs`) and, optionally, the barcodes of **normal cells**.

### Normal cells: which reference to use

Only AtaCNV uses a reference (epiAneufinder and CONGASp do not); it is optional but improves the
calls. Choose in this order:

1. **You have a per-cell annotation** (yours or the authors' of a public dataset) →
   `normal_from_annotation` → `cna_consensus`.
2. **No annotation, solid tumour** → `scatomic` → `cna_consensus` (scATOMIC is trained on solid
   tumours; it does not recognise malignant cells of blood cancers).
3. **Otherwise** (e.g. lymphoma, leukaemia without annotation) → `cna_consensus` without
   `normal_barcodes`: AtaCNV selects a normal reference automatically.

**Annotation format** (CSV or TSV, may be gzipped, one row per cell, header required):

| column | required | content |
|---|---|---|
| `barcode` | yes | cell barcode as in the 10x output, e.g. `AAACAGCCAAGTTATC-1` |
| `sample` | if the file holds several samples | sample name, e.g. `1015-02_1_1` (use `{sample}` in a batch) |
| `normal` | no | `TRUE`/`FALSE`; without it every listed cell is normal |

Other columns are ignored. The module stops with a clear message when a column is missing, the
sample is not in the file (the available samples are listed) or a value is not valid; with fewer
than 30 normal cells AtaCNV falls back to its automatic reference.

### Steps

1. **Count matrix** – unique fragments per cell in the hg38 1 Mb bins of AtaCNV.
2. **Tools** – AtaCNV (copy ratio, gain > 1.05, loss < 0.95), epiAneufinder (1 Mb windows),
   CONGASp (K = 2–4 by BIC, clone copy numbers projected on the cells). Settings follow
   [toolEval](https://github.com/onAir-CNA/toolEval).
3. **Bootstrap** – each tool is re-run on `n_boot` subsamples of the fragments (`boot_fraction`
   kept). Stability = agreement (Cohen's kappa) between each replicate and the full data: it tells
   which tool is the most reproducible on *this* sample (reproducibility, not accuracy).
4. **Consensus** – per cell and bin, vote of the tools weighted by stability; tools with stability below 0.5 (`ONAIR_MIN_KAPPA`) do not vote, the most stable tool always does; autosomes only.

### Report (`report.html`, one page)

- **Data checks** – median fragments per cell against the minimum validated in the toolEval
  coverage analysis for AtaCNV (DV90 subsampled to 25–67 % depth: ~12,000 median fragments per
  cell); below it, per-cell calls are noisy and the sample-level results should be used. No
  validated threshold yet for epiAneufinder and CONGASp. Also states whether AtaCNV used the given
  normal cells or its automatic reference.
- **Tools** – stability of each tool, its weight in the consensus, the most stable one.
- **Altered chromosome arms** and **one genome-wide profile**.

Files: `consensus_bins.tsv` (per 1 Mb bin, every tool and the consensus), `consensus_arms.tsv`,
`consensus_cell_calls.tsv.gz` (per cell × bin), `robustness_summary.tsv`, and every tool's own
results in `tools/<tool>/full/` and `tools/<tool>/boot_XX/`.

## The RNA CNA module (`rna_cnv`)

An independent check of the ATAC calls with the RNA of the same cells (multiome): infercnvpy on the
cellranger-arc matrix, with the same normal cells as reference. Each cell's score per chromosome arm is a
z-score against the reference cells; a cell carries a gain/loss when |z| > 3, the sample when at least 30%
of the analysed cells do (as in the CNA module). At most 5,000 analysed cells are used (random, fixed seed).
Given the `cna_consensus` output of the same sample, it also reports the per-arm agreement (Cohen's κ) and
the per-cell correlation between ATAC and RNA. Files: `rna_cnv_arms.tsv`, `rna_cnv_cell_arm_z.tsv.gz`,
`rna_cnv_cell_arm_calls.tsv.gz`, `rna_cnv_heatmap.png`, `atac_vs_rna_*.tsv`.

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

## Third-party licences

Some modules run software that its makers distribute under their own licences. **By installing or running these
modules you confirm that you have read and accepted them**:

- **cellranger-arc** (`arc_count`, from `repbioinfo/cellranger_atac`) and **Cell Ranger** (rCASC2 images) –
  [10x Genomics End User Software License Agreement](https://www.10xgenomics.com/legal/end-user-software-license-agreement)
- **bcl2fastq2** (rCASC2 `demultiplexing`) – [Illumina software licence terms](https://www.illumina.com/company/legal.html)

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
