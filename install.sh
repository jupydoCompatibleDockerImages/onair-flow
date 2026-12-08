#!/usr/bin/env bash
# OnAir Flow installer: builds the GUI, prepares the module images, installs the example data
# and starts the GUI on http://localhost:<port>.
#
#   ./install.sh [--data DIR] [--port N] [--no-examples] [--with-arc] [--pull-bulk] [--no-carngs]
#                [--rcasc2-cellranger /path/cellranger-10.1.0.tar] [--build] [--no-start]
#
# Images published by the GitHub Action (ghcr.io/<owner>/onair-*) are pulled when available,
# otherwise (or with --build) they are built locally. Set ONAIR_REGISTRY to use another owner.
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DATA=${ONAIR_DATA:-$HOME/onair-data}
PORT=3000
EXAMPLES=1; WITH_ARC=0; PULL_BULK=0; START=1; CR_TAR=""; BUILD=0; CARNGS=1
REGISTRY=${ONAIR_REGISTRY:-ghcr.io/jupydocompatibledockerimages}
TOOLEVAL_PARTS_URL=https://media.githubusercontent.com/media/onAir-CNA/toolEval/main/docker_image_parts
CAR_NGS_V2_ZIP=https://github.com/ReproducibleBioinformatics/CAR_NGS_V2/archive/refs/heads/main.zip
CAR_NGS_V2_LFS=https://media.githubusercontent.com/media/ReproducibleBioinformatics/CAR_NGS_V2/main
# CAR-NGS pipelines (Fairflow): their .bala files are installed from the official repository, not copied here
CARNGS_REPO=${ONAIR_CARNGS_REPO:-Fairflow-BioinformaticsFramework/CAR-NGS_Backend}
ARC_REFERENCE_URL=${ARC_REFERENCE_URL:-https://cf.10xgenomics.com/supp/cell-arc/refdata-cellranger-arc-GRCh38-2020-A-2.0.0.tar.gz}
ONAIR_EXAMPLES_URL=${ONAIR_EXAMPLES_URL:-https://github.com/jupydoCompatibleDockerImages/onair-flow/releases/download/examples-v1}

while (( $# )); do
  case $1 in
    --data) DATA=$2; shift ;;
    --port) PORT=$2; shift ;;
    --no-examples) EXAMPLES=0 ;;
    --with-arc) WITH_ARC=1 ;;
    --pull-bulk) PULL_BULK=1 ;;
    --rcasc2-cellranger) CR_TAR=$2; shift ;;
    --no-start) START=0 ;;
    --build) BUILD=1 ;;
    --no-carngs) CARNGS=0 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
  shift
done

c_ok=$'\e[32m'; c_info=$'\e[36m'; c_warn=$'\e[33m'; c_err=$'\e[31m'; c_off=$'\e[0m'
info() { echo "${c_info}==>${c_off} $*"; }
ok()   { echo "${c_ok}  ✓${c_off} $*"; }
warn() { echo "${c_warn}  !${c_off} $*"; }
die()  { echo "${c_err}  ✗ $*${c_off}" >&2; exit 1; }
have_image() { docker image inspect "$1" >/dev/null 2>&1; }
# the published images carry the commit they were built from (tag sha-<commit>): use the one of this checkout,
# so the code and the images always match ("latest" can lag behind while GitHub Actions is still building)
COMMIT=$(git -C "$REPO" rev-parse --short=7 HEAD 2>/dev/null || true)
# get_image <local tag> <published name> <build context> [dockerfile]: pull the published image, else build
get_image() {
  local tag=$1 remote=$REGISTRY/$2:${COMMIT:+sha-$COMMIT} ctx=$3 file=${4:-$3/Dockerfile}
  [[ -n "$COMMIT" ]] || remote=$REGISTRY/$2:latest
  if (( ! BUILD )) && docker pull -q "$remote" >/dev/null 2>&1; then
    docker tag "$remote" "$tag" && ok "$tag (pulled $remote)"
  else
    docker build -q -f "$file" -t "$tag" "$ctx" >/dev/null && ok "$tag (built locally)"
  fi
}

# ── 1. prerequisites ─────────────────────────────────────────────────────────
info "Checking prerequisites"
command -v docker >/dev/null || die "docker not found: install Docker first (https://docs.docker.com/engine/install/)"
docker info >/dev/null 2>&1 || die "cannot talk to the docker daemon: start Docker, or add your user to the 'docker' group"
command -v curl >/dev/null || die "curl not found"
command -v unzip >/dev/null || die "unzip not found"
ok "docker $(docker version --format '{{.Server.Version}}')"
mkdir -p "$DATA"
DATA=$(cd "$DATA" && pwd)
ok "data folder: $DATA"

# ── 2. GUI image ─────────────────────────────────────────────────────────────
info "GUI image"
get_image onair/flow-gui:0.1 onair-flow-gui "$REPO" "$REPO/gui/Dockerfile"

# ── 3. module images ─────────────────────────────────────────────────────────
info "Preparing module images"
get_image onair/decrypt:0.1 onair-decrypt "$REPO/modules/decrypt"
get_image onair/scatomic:0.1 onair-scatomic "$REPO/modules/scatomic"
get_image onair/rna_cnv:0.1 onair-rna-cnv "$REPO/modules/rna_cnv"

if (( ! BUILD )) && docker pull -q "$REGISTRY/onair-cna:latest" >/dev/null 2>&1; then
  docker tag "$REGISTRY/onair-cna:latest" onair/cna:0.1 && ok "onair/cna:0.1 (pulled)"
else
if ! have_image jupyter-r-bioinfo:final; then
  info "Downloading the toolEval image (about 5 GB, from github.com/onAir-CNA/toolEval)"
  tmp=$(mktemp -d)
  for a in a b c; do for b in {a..z}; do
    part=jupyter-r-bioinfo-final.tar.gz.part_$a$b
    curl -sfL -o "$tmp/$part" "$TOOLEVAL_PARTS_URL/$part" || { rm -f "$tmp/$part"; break 2; }
    printf '.'
  done; done; echo
  ls "$tmp"/*.part_* >/dev/null 2>&1 || die "could not download the toolEval image parts"
  cat "$tmp"/*.part_* | docker load >/dev/null
  rm -rf "$tmp"
fi
docker build -q -t onair/cna:0.1 "$REPO/modules/cna" >/dev/null && ok "onair/cna:0.1 (built on top of jupyter-r-bioinfo:final)"
fi

if (( WITH_ARC )); then
  info "Pulling cellranger-arc (repbioinfo/cellranger_atac, about 26 GB)"
  docker pull -q repbioinfo/cellranger_atac:latest >/dev/null
  docker build -q -t onair/arc-count:0.1 "$REPO/modules/arc_count" >/dev/null && ok "onair/arc-count:0.1"
  # GRCh38 reference published by 10x Genomics (about 15 GB): needed by arc_count and by the FASTQ example
  R=$DATA/references/refdata-cellranger-arc-GRCh38-2020-A-2.0.0
  if [[ ! -f "$R/reference.json" ]]; then
    info "Downloading the cellranger-arc GRCh38 reference (about 15 GB) to $DATA/references"
    mkdir -p "$DATA/references"
    curl -sfL "$ARC_REFERENCE_URL" | tar -xz -C "$DATA/references" && ok "reference $R" \
      || warn "reference not downloaded: get it from $ARC_REFERENCE_URL into $DATA/references"
  else
    ok "reference $R"
  fi
else
  warn "cellranger-arc not installed (use --with-arc): the arc_count module will not run"
fi

if (( PULL_BULK )); then
  info "Pulling the bulk RNA-seq images (CAR_NGS_V2)"
  for m in qc_report skewer rsemstarindex rsemstar annotation pca deseq2 filter; do
    docker pull -q ghcr.io/reproduciblebioinformatics/docker4seq-$m-v2:latest >/dev/null && ok "docker4seq-$m-v2"
  done
else
  ok "bulk RNA-seq images will be pulled automatically at their first run"
fi

CAR=""
fetch_car() {
  [[ -n "$CAR" ]] && return
  CAR=$(mktemp -d)
  curl -sfL -o "$CAR/car.zip" "$CAR_NGS_V2_ZIP" || die "could not download CAR_NGS_V2"
  unzip -q "$CAR/car.zip" -d "$CAR" && CAR=$CAR/CAR_NGS_V2-main
}

# GitHub zip archives contain Git LFS pointers instead of the large files: fetch the real content
resolve_lfs() {  # resolve_lfs <local dir> <path of that dir inside CAR_NGS_V2>
  local dir=$1 repo_path=$2 f
  while IFS= read -r -d '' f; do
    head -c 60 "$f" | grep -aq "git-lfs.github.com/spec" || continue
    curl -sfL -o "$f.tmp" "$CAR_NGS_V2_LFS/$repo_path/${f#$dir/}" && mv "$f.tmp" "$f" \
      || { rm -f "$f.tmp"; die "could not download the LFS file ${f#$dir/}"; }
  done < <(find "$dir" -type f -size -1024c -print0)
}

if [[ -n "$CR_TAR" ]]; then
  [[ -f "$CR_TAR" ]] || die "cellranger tarball not found: $CR_TAR"
  info "Building the rCASC2 images with $(basename "$CR_TAR")"
  fetch_car
  for m in cellranger_index cellranger_count matrix_reshaper; do
    d=$CAR/rCASC2/$m/docker
    cp "$CR_TAR" "$d/cellranger-10.1.0.tar"
    docker build -q -t ghcr.io/reproduciblebioinformatics/rcasc2-$m-v2:latest "$d" >/dev/null && ok "rcasc2-$m-v2 (built locally)"
  done
  warn "rcasc2/demultiplexing needs bcl2fastq (Illumina licence): build it from CAR_NGS_V2/rCASC2/demultiplexing/docker"
else
  ok "rCASC v2 images (built by CAR_NGS_V2 on GitHub) are pulled automatically at their first run"
fi

# ── 3b. CAR-NGS pipelines and their test data, from their repository ───────
if (( CARNGS )); then
  info "Installing the CAR-NGS pipelines from github.com/$CARNGS_REPO"
  command -v git >/dev/null || die "git not found"
  C=$DATA/.onair/catalog; X=$DATA/examples/carngs
  src=$(mktemp -d)
  # sparse checkout: only the .bala files and, unless --no-examples, the test data folders
  # (git, not the GitHub API: no rate limit; written for old git versions too, e.g. 2.25)
  git init -q "$src/r" && git -C "$src/r" remote add origin "https://github.com/$CARNGS_REPO.git"
  git -C "$src/r" config core.sparseCheckout true
  { echo '/*/*.bala'
    (( EXAMPLES )) && printf '%s\n' '/*/Data/' '/*/Genome/' '/*/genome/' '/SCI/test_dataset/'
  } > "$src/r/.git/info/sparse-checkout"
  git -C "$src/r" fetch -q --depth 1 --filter=blob:none origin main 2>/dev/null \
    || git -C "$src/r" fetch -q --depth 1 origin main || die "could not download github.com/$CARNGS_REPO"
  git -C "$src/r" checkout -q FETCH_HEAD || die "could not check out github.com/$CARNGS_REPO"
  n=0
  for f in "$src"/r/*/*.bala; do
    dir=$(basename "$(dirname "$f")"); group=carngs_$(echo "$dir" | tr 'A-Z-' 'a-z_')
    mkdir -p "$C/$group" && cp "$f" "$C/$group/"
    printf '{"title": "%s", "parent": "CAR-NGS", "source": "https://github.com/%s/tree/main/%s"}\n' \
      "${dir//_/ }" "$CARNGS_REPO" "$dir" > "$C/$group/group.json"
    n=$((n + 1))
  done
  ok "$n CAR-NGS modules (their images are pulled at the first run)"
  if (( EXAMPLES )); then
    for d in "$src"/r/*/; do
      dir=$(basename "$d")
      for sub in Data Genome genome test_dataset; do
        [[ -d "$d$sub" && ! -e "$X/$dir/$sub" ]] || continue
        mkdir -p "$X/$dir" && cp -r "$d$sub" "$X/$dir/"
        # genomes are split in parts in the repository: rebuild the FASTA once here
        if [[ -f "$X/$dir/$sub/extractAndRecombine.sh" ]]; then
          (cd "$X/$dir/$sub" && bash extractAndRecombine.sh >/dev/null 2>&1 && rm -f extractAndRecombine.sh part_* *.part* split_*.gz) \
            || warn "could not rebuild the genome of $dir"
        fi
      done
    done
    # WGS has no test data in its repository: a small public E. coli run (SRA) with the official config
    if [[ -d "$X/WholeGenomeSequencing" || -f "$C/carngs_wholegenomesequencing/wgs_pipeline.bala" ]] && [[ ! -d "$X/WholeGenomeSequencing/config" ]]; then
      mkdir -p "$X/WholeGenomeSequencing/project" "$X/WholeGenomeSequencing/config"
      echo SRR2584863 > "$X/WholeGenomeSequencing/project/accession.txt"
      { echo '# Test: E. coli REL606 (Lenski experiment), one public Illumina run (SRR2584863), no BQSR.'
        echo 'PROJECT_DIR=/data'; echo 'INPUT_MODE=SRA'
        echo 'REFERENCE_URL=https://ftp.ncbi.nlm.nih.gov/genomes/all/GCA/000/017/985/GCA_000017985.1_ASM1798v1/GCA_000017985.1_ASM1798v1_genomic.fna.gz'
        echo 'RUN_BQSR=false'; echo 'THREADS=8'; echo 'JAVA_MEM=16g'
        curl -sfL "https://raw.githubusercontent.com/$CARNGS_REPO/main/WholeGenomeSequencing/generalized_wgs_pipeline_with_docker_READY/config.sh"
      } > "$X/WholeGenomeSequencing/config/config.sh"
    fi
    ok "CAR-NGS test data in $X"
  fi
  rm -rf "$src"
fi

# ── 4. example data ──────────────────────────────────────────────────────────
if (( EXAMPLES )); then
  info "Installing example data in $DATA/examples"
  E=$DATA/examples; mkdir -p "$E"
  if [[ ! -d "$E/bulk_rnaseq/raw_data" || ! -d "$E/rcasc2/fastq" ]]; then
    fetch_car
    mkdir -p "$E/bulk_rnaseq" "$E/rcasc2"
    cp -r "$CAR/BulkRNASeq/testdata/raw_data" "$CAR/BulkRNASeq/testdata/Genome" "$E/bulk_rnaseq/"
    cp -r "$CAR/rCASC2/testdata/fastq" "$CAR/rCASC2/testdata/reference" "$E/rcasc2/"
  fi
  resolve_lfs "$E/bulk_rnaseq" BulkRNASeq/testdata
  resolve_lfs "$E/rcasc2" rCASC2/testdata
  ok "bulk RNA-seq (Drosophila, 15 FASTQ) and rCASC2 (PBMC chr21) test data"
  # OnAir examples (anonymised), attached to a GitHub release of this repo:
  #   onair_cell_lines  two cancer cell lines, 250 cells each: ATAC fragments + RNA matrix (CNA, RNA CNA, batch)
  #   onair_fastq_mini  public 10x multiome PBMC reads, reduced: FASTQ for cellranger-arc (one sample and a batch folder)
  for t in onair_cell_lines onair_fastq_mini; do
    if [[ ! -d "$E/$t" ]]; then
      curl -sfL "$ONAIR_EXAMPLES_URL/$t.tar.gz" | tar -xz -C "$E" 2>/dev/null || rm -rf "$E/$t"
    fi
    [[ -d "$E/$t" ]] && ok "OnAir example $t" || warn "OnAir example $t not available ($ONAIR_EXAMPLES_URL/$t.tar.gz)"
  done
fi
[[ -n "$CAR" ]] && rm -rf "$(dirname "$CAR")"

# ── 5. control script + start ────────────────────────────────────────────────
KEEP=$( [[ -f "$REPO/onair.env" ]] && grep -v -E '^ONAIR_(DATA|PORT)=' "$REPO/onair.env" | sort -u || true)
cat > "$REPO/onair.env" <<EOF
ONAIR_DATA=$DATA
ONAIR_PORT=$PORT
EOF
[[ -n "$KEEP" ]] && echo "$KEEP" >> "$REPO/onair.env"
chmod +x "$REPO/onair"
ok "settings saved in onair.env"
if (( START )); then
  "$REPO/onair" restart
fi
echo
echo "${c_ok}OnAir Flow is installed.${c_off}"
echo "  GUI:          http://localhost:$PORT"
echo "  data folder:  $DATA"
echo "  control:      ./onair start | stop | restart | status | logs"
