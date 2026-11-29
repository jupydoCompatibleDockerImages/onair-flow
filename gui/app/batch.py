"""
Batch runs: one workflow executed once per row of a sample sheet.

Node values may contain {column} placeholders, filled from each row (e.g. atac_prefix =
"LBCL_scAtlas_{sample}_snATAC"). A sample sheet can be typed/pasted as CSV or detected from a
folder with a regular expression whose named groups become columns ((?P<sample>...) is required).
At most `parallel` rows run at the same time; failed rows can be retried.
"""
from __future__ import annotations

import copy
import csv
import io
import json
import re
import threading
import time
import uuid
from pathlib import Path

PLACEHOLDER = re.compile(r"\{(\w+)\}")
ACTIVE = ("running", "queued")


def parse_sheet(text: str) -> list[dict]:
    """CSV or TSV with a header line; a 'sample' column is required."""
    text = text.strip()
    if not text:
        raise ValueError("the sample sheet is empty")
    dialect = "excel-tab" if "\t" in text.splitlines()[0] else "excel"
    rows = [{k.strip(): (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(io.StringIO(text), dialect=dialect)]
    if not rows or "sample" not in rows[0]:
        raise ValueError("the sample sheet needs a header with a 'sample' column")
    seen = set()
    for r in rows:
        if not r["sample"]:
            raise ValueError("every row needs a sample name")
        if r["sample"] in seen:
            raise ValueError(f"duplicate sample {r['sample']}")
        seen.add(r["sample"])
    return rows


def scan_folder(folder: Path, regex: str, recursive: bool = False) -> list[dict]:
    """One row per distinct (?P<sample>...) value; other named groups become columns."""
    rx = re.compile(regex)
    if "sample" not in rx.groupindex:
        raise ValueError("the regular expression needs a named group (?P<sample>...)")
    rows: dict[str, dict] = {}
    files = sorted(folder.rglob("*") if recursive else folder.iterdir())
    for p in files:
        if not p.is_file():
            continue
        rel = str(p.relative_to(folder))
        m = rx.search(rel)
        if not m:
            continue
        g = {k: v or "" for k, v in m.groupdict().items()}
        row = rows.setdefault(g["sample"], {"sample": g["sample"], "folder": str(p.parent), "n_files": 0})
        for k, v in g.items():
            row.setdefault(k, v)
        row["n_files"] += 1
    return list(rows.values())


def fill(workflow: dict, row: dict) -> dict:
    """Copy of the workflow with {column} placeholders replaced by the row values."""
    wf = copy.deepcopy(workflow)

    def sub(v):
        if not isinstance(v, str):
            return v
        def rep(m):
            if m.group(1) not in row:
                raise ValueError(f"placeholder {{{m.group(1)}}} is not a column of the sample sheet")
            return row[m.group(1)]
        return PLACEHOLDER.sub(rep, v)

    for n in wf["nodes"]:
        n["values"] = {k: sub(v) for k, v in (n.get("values") or {}).items()}
    for e in wf.get("edges", []):
        if e.get("subpath"):
            e["subpath"] = sub(e["subpath"])
    wf["name"] = f"{workflow.get('name', 'workflow')} · {row['sample']}"
    return wf


def placeholders(workflow: dict) -> set[str]:
    out = set()
    for n in workflow["nodes"]:
        for v in (n.get("values") or {}).values():
            if isinstance(v, str):
                out |= set(PLACEHOLDER.findall(v))
    for e in workflow.get("edges", []):
        out |= set(PLACEHOLDER.findall(e.get("subpath") or ""))
    return out


class BatchManager:
    def __init__(self, engine, state_dir: Path):
        self.engine = engine
        self.dir = state_dir / "batches"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.batches: dict[str, dict] = {}
        self.lock = threading.Lock()
        for f in self.dir.glob("*.json"):
            try:
                b = json.loads(f.read_text())
            except json.JSONDecodeError:
                continue
            for r in b["rows"]:
                if r["status"] == "waiting" and b["status"] == "running":
                    r["status"] = "interrupted"
            if b["status"] == "running":
                b["status"] = "interrupted"
            self.batches[b["id"]] = b

    def _save(self, b):
        (self.dir / f"{b['id']}.json").write_text(json.dumps(b, indent=1))

    def submit(self, workflow: dict, rows: list[dict], parallel: int, owner: str, run_root: Path, check,
               limits: tuple[int, int] = (1, 0)) -> dict:
        missing = placeholders(workflow) - set(rows[0])
        if missing:
            raise ValueError("placeholders without a sample sheet column: " + ", ".join(sorted(missing)))
        for r in rows:                      # validate every row before starting anything
            check(fill(workflow, r))
        bid = time.strftime("batch-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        b = {"id": bid, "name": workflow.get("name", "workflow"), "owner": owner, "created": time.time(),
             "status": "running", "parallel": max(1, int(parallel)), "workflow": workflow, "limits": list(limits),
             "run_root": str(run_root / bid),
             "rows": [{"sample": r["sample"], "values": r, "status": "waiting", "job": None, "attempts": 0} for r in rows]}
        with self.lock:
            self.batches[bid] = b
        self._save(b)
        threading.Thread(target=self._loop, args=(b,), daemon=True).start()
        return b

    def _job_status(self, jid):
        j = self.engine.jobs.get(jid)
        return j["status"] if j else "missing"

    def _loop(self, b):
        while True:
            running = 0
            for r in b["rows"]:
                if r["job"] and r["status"] in ACTIVE:
                    r["status"] = self._job_status(r["job"])
                if r["status"] in ACTIVE:
                    running += 1
            if b.get("cancel"):
                for r in b["rows"]:
                    if r["status"] == "waiting":
                        r["status"] = "cancelled"
            for r in b["rows"]:
                if running >= b["parallel"] or b.get("cancel"):
                    break
                if r["status"] == "waiting":
                    try:
                        job = self.engine.submit_workflow(fill(b["workflow"], r["values"]), owner=b["owner"],
                                                          run_root=Path(b["run_root"]), run_name=r["sample"],
                                                          limits=tuple(b.get("limits", (1, 0))))
                        r.update(job=job["id"], status="running", attempts=r["attempts"] + 1)
                        running += 1
                    except Exception as exc:  # noqa: BLE001 - keep the batch going, show the error on the row
                        r.update(status="error", error=str(exc))
            self._save(b)
            if not running and not any(r["status"] == "waiting" for r in b["rows"]):
                break
            time.sleep(3)
        counts = self.counts(b)
        b["status"] = "cancelled" if b.get("cancel") else ("done" if counts.get("done", 0) == len(b["rows"]) else "error")
        b["ended"] = time.time()
        self._save(b)

    @staticmethod
    def counts(b) -> dict:
        c: dict[str, int] = {}
        for r in b["rows"]:
            c[r["status"]] = c.get(r["status"], 0) + 1
        return c

    def cancel(self, bid):
        b = self.batches[bid]
        b["cancel"] = True
        for r in b["rows"]:
            if r["job"] and r["status"] in ACTIVE:
                self.engine.cancel(r["job"])

    def retry(self, bid):
        b = self.batches[bid]
        if b["status"] == "running":
            raise ValueError("the batch is still running")
        for r in b["rows"]:
            if r["status"] in ("error", "cancelled", "interrupted", "missing"):
                r["status"] = "waiting"
                r.pop("error", None)
        b.pop("cancel", None)
        b["status"] = "running"
        self._save(b)
        threading.Thread(target=self._loop, args=(b,), daemon=True).start()
        return b
